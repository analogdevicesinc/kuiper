"""Fast test for analog composite video in a capture.

Energy alone cannot tell an FPV transmitter from Wi-Fi. What only analog video
has is horizontal sync: FM-demodulate the capture and the baseband repeats at
the line rate (15 734 Hz for NTSC, 15 625 Hz for PAL). This module measures
that periodicity. It needs only a few milliseconds of signal and is used by the
classifier; the full picture decoder lives in `fpvscan.demod`.

Three pieces of evidence are required before a capture is called video:

* the autocorrelation of the demodulated baseband has a peak at the line
  period that stands clear of the autocorrelation between line multiples
  (a bursty off-centre carrier gives a slowly decaying autocorrelation that is
  high everywhere, which is not a peak);
* the measured line rate is within 0.15 % of NTSC or PAL (they differ by 0.7 %);
* folding the baseband at that period shows one compact sync pulse occupying
  roughly 7.5 % of the line at one extreme of the level range.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from .types import Capture, VideoProbe

LINE_RATE = {"NTSC": 15734.264, "PAL": 15625.0}
SYNC_DUTY = 0.075             # 4.7 us of a 63.6 / 64 us line
RATE_TOLERANCE = 0.0015
_MIN_LINES = 12
_MAX_LINES = 64


def fm_discriminate(iq: np.ndarray, fs: float) -> np.ndarray:
    """Instantaneous frequency in Hz (length len(iq)-1)."""
    return np.angle(iq[1:] * np.conj(iq[:-1])).astype(np.float32) * np.float32(fs / (2.0 * np.pi))


def _peak(ac: np.ndarray, centre: float, half: float):
    """Location (fractional lag) and height of the autocorrelation maximum near `centre`."""
    lo = max(int(np.floor(centre - half)), 1)
    hi = min(int(np.ceil(centre + half)) + 1, len(ac) - 1)
    if hi - lo < 1:
        return centre, 0.0
    k = lo + int(np.argmax(ac[lo:hi]))
    y0, y1, y2 = ac[k - 1], ac[k], ac[k + 1]
    den = y0 - 2.0 * y1 + y2
    frac = 0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0
    frac = float(np.clip(frac, -0.5, 0.5))
    return k + frac, float(y1)


def _circular_runs(mask: np.ndarray) -> int:
    """Number of runs of True in a circular boolean array."""
    if not mask.any():
        return 0
    if mask.all():
        return 1
    return int(np.count_nonzero(mask & ~np.roll(mask, 1)))


def probe_video(cap: Capture, max_samples: int = 1 << 18, threshold: float = 0.35) -> VideoProbe:
    """Decide whether `cap` holds FM-modulated composite video.

    The capture should be roughly centred on the signal and at least a few
    milliseconds long, sampled at 8 MSPS or more.
    """
    fs = float(cap.fs)
    iq = np.asarray(cap.iq[:max_samples])
    n_line = fs / LINE_RATE["PAL"]
    if len(iq) < _MIN_LINES * n_line:
        return VideoProbe(is_video=False, details={"reason": "capture too short"})

    z = iq - iq.mean()
    env = np.abs(z)
    env_mean = float(env.mean())
    if env_mean <= 0:
        return VideoProbe(is_video=False, details={"reason": "no signal"})
    envelope_cv = float(env.std() / env_mean)

    d = fm_discriminate(z, fs)

    # Keep the luminance band, drop to about 4 MSPS.
    dec = max(1, int(fs // 4e6))
    taps = signal.firwin(16 * dec + 1, 1.0e6, fs=fs).astype(np.float32)
    v = signal.fftconvolve(d, taps, mode="same")[::dec]
    fsd = fs / dec
    lo_c, hi_c = np.percentile(v, [0.5, 99.5])      # tame FM clicks
    v = np.clip(v, lo_c, hi_c)
    # A video modulator is AC coupled, so the time-average of the instantaneous
    # frequency is the nominal carrier.
    carrier_offset = float(v.mean())
    v = v - v.mean()

    nfft = int(2 ** np.ceil(np.log2(2 * len(v))))
    ac = np.fft.irfft(np.abs(np.fft.rfft(v, nfft)) ** 2)[: len(v) // 2]
    if ac[0] <= 0:
        return VideoProbe(is_video=False, envelope_cv=envelope_cv, details={"reason": "flat baseband"})
    ac = ac / ac[0]

    # Find the line period: coarse at one line, then refine at 2, 4, 8, ... lines.
    t_mid = 0.5 * (1.0 / LINE_RATE["NTSC"] + 1.0 / LINE_RATE["PAL"]) * fsd
    lag, score1 = _peak(ac, t_mid, 0.015 * t_mid)
    period = lag
    k = 2
    scores = [score1]
    while k * period * 1.01 + 2 < len(ac) and k <= _MAX_LINES:
        lag_k, s_k = _peak(ac, k * period, max(1.5, 0.004 * k * period))
        if s_k < 0.5 * score1:
            break
        period = lag_k / k
        scores.append(s_k)
        k *= 2
    lines_used = k // 2
    line_rate = fsd / period

    # Autocorrelation between line multiples: near zero for video, as high as
    # the "peak" for anything whose baseband merely varies slowly.
    b_lo, b_hi = int(0.3 * period), int(0.7 * period)
    baseline = float(np.median(ac[b_lo:b_hi])) if b_hi > b_lo else 0.0
    raw = min(score1, float(np.mean(scores[:3])))
    score = float(np.clip(raw - max(baseline, 0.0), 0.0, 1.0))

    err = {name: abs(line_rate - f) / f for name, f in LINE_RATE.items()}
    standard = min(err, key=err.get)
    rate_ok = err[standard] < RATE_TOLERANCE

    # Fold onto one line period to find the sync pulse and its polarity.
    nbins = 128
    phase = (np.arange(len(v)) / period) % 1.0
    bins = np.minimum((phase * nbins).astype(np.int64), nbins - 1)
    prof = np.bincount(bins, weights=v, minlength=nbins) / np.maximum(np.bincount(bins, minlength=nbins), 1)
    p_lo, p_hi = float(prof.min()), float(prof.max())
    span = p_hi - p_lo
    low_mask = prof < p_lo + 0.3 * span if span > 0 else np.zeros(nbins, bool)
    high_mask = prof > p_hi - 0.3 * span if span > 0 else np.zeros(nbins, bool)
    frac_low, frac_high = float(low_mask.mean()), float(high_mask.mean())

    def plausible(frac, mask):
        return 0.045 <= frac <= 0.13 and _circular_runs(mask) == 1

    ok_low, ok_high = plausible(frac_low, low_mask), plausible(frac_high, high_mask)
    if ok_high and (not ok_low or abs(frac_high - SYNC_DUTY) < abs(frac_low - SYNC_DUTY)):
        polarity = -1
    else:
        polarity = 1
    sync_seen = ok_low or ok_high

    is_video = bool(score >= threshold and rate_ok and sync_seen)
    p1, p99 = np.percentile(d, [1, 99])
    return VideoProbe(
        is_video=is_video,
        standard=standard if is_video else None,
        line_rate_hz=float(line_rate),
        score=score,
        polarity=polarity,
        envelope_cv=envelope_cv,
        carrier_offset_hz=carrier_offset,
        details={
            "line_rate_error": float(err[standard]),
            "nearest_standard": standard,
            "rate_ok": bool(rate_ok),
            "sync_seen": bool(sync_seen),
            "lines_used": int(lines_used),
            "score_raw": float(raw),
            "baseline": baseline,
            "sync_fraction_low": frac_low,
            "sync_fraction_high": frac_high,
            "deviation_p1_hz": float(p1),
            "deviation_p99_hz": float(p99),
        },
    )
