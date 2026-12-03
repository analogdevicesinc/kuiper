"""Measurements on a video waveform, used to compare synthetic signals with
recordings of the real transmitter and to test the generator.

These work on any FM-demodulated or composite baseband in which sync is the
most negative excursion; they make no use of what the generator knows.
"""
from __future__ import annotations

from typing import Tuple

import numpy as np
from scipy import signal

from ..types import Capture
from .oracle import fm_demodulate


def sync_pulses(baseband: np.ndarray, fs: float, lowpass_hz: float = 1.5e6) -> Tuple[np.ndarray, np.ndarray, float, float]:
    """Find sync pulses in a baseband with negative-going sync.

    Returns (start, width, tip_level, blank_level): leading-edge positions in
    samples (fractional) and widths in seconds, both measured at half the sync
    depth, plus the two levels in the units of `baseband`.
    """
    x = np.asarray(baseband, dtype=np.float64)
    taps = signal.firwin(101, lowpass_hz, fs=fs)
    v = signal.fftconvolve(x, taps, mode="same")
    tip = float(np.percentile(v, 1.0))
    span = float(np.percentile(v, 99.5)) - tip
    # blanking: the most populated level in the lower part of the range, above the tip
    hist, edges = np.histogram(v, bins=400)
    centres = 0.5 * (edges[1:] + edges[:-1])
    sel = (centres > tip + 0.12 * span) & (centres < tip + 0.45 * span)
    if not sel.any() or hist[sel].max() == 0:
        return np.zeros(0), np.zeros(0), tip, tip
    blank = float(centres[sel][np.argmax(hist[sel])])
    mid = 0.5 * (tip + blank)
    below = v < mid
    fall = np.flatnonzero(~below[:-1] & below[1:])
    rise = np.flatnonzero(below[:-1] & ~below[1:])
    if len(fall) == 0 or len(rise) == 0:
        return np.zeros(0), np.zeros(0), tip, blank
    f_pos = fall + (v[fall] - mid) / (v[fall] - v[fall + 1])
    r_pos = rise + (v[rise] - mid) / (v[rise] - v[rise + 1])
    j = np.searchsorted(r_pos, f_pos)
    ok = j < len(r_pos)
    starts = f_pos[ok]
    widths = (r_pos[j[ok]] - starts) / fs
    # refine the levels: tip from inside the pulses, blank from just after them
    return starts, widths, tip, blank


def measure_video(source, fs: float = None, standard_hint: str = None) -> dict:
    """Measure line timing, sync, burst and levels.

    `source` is a Capture (FM demodulated here, levels in Hz) or a baseband
    array with `fs` given (levels in its own units).
    """
    if isinstance(source, Capture):
        fs = float(source.fs)
        iq = np.asarray(source.iq)
        env = np.abs(iq)
        x = fm_demodulate(iq, fs).astype(np.float64)
        out = {"envelope_mean": float(env.mean()), "envelope_cv": float(env.std() / max(env.mean(), 1e-9)),
               "carrier_offset": float(x.mean())}
    else:
        x = np.asarray(source, dtype=np.float64)
        out = {}
    starts, widths, tip, blank = sync_pulses(x, fs)
    out.update(tip_level=tip, blank_level=blank, sync_depth=blank - tip)
    if len(starts) < 20:
        out["valid"] = False
        return out
    is_h = np.abs(widths - 4.7e-6) < 0.7e-6
    is_eq = np.abs(widths - 2.3e-6) < 0.6e-6
    is_broad = np.abs(widths - 27.2e-6) < 1.5e-6
    hs = starts[is_h]
    gaps = np.diff(hs)
    nominal = fs / 15680.0
    good = np.abs(gaps - nominal) < 0.03 * nominal
    if good.sum() < 10:
        out["valid"] = False
        return out
    period0 = float(np.median(gaps[good]))
    k = np.round((hs - hs[0]) / period0)
    coef = np.polyfit(k, hs, 1)
    resid = hs - np.polyval(coef, k)
    keep = np.abs(resid) < 0.01 * period0
    coef = np.polyfit(k[keep], hs[keep], 1)
    period = float(coef[0])
    resid = hs[keep] - np.polyval(coef, k[keep])
    out.update(valid=True, line_period=period / fs, line_rate=fs / period,
               hsync_width=float(np.median(widths[is_h])), hsync_jitter=float(resid.std() / fs),
               n_hsync=int(is_h.sum()), n_eq=int(is_eq.sum()), n_broad=int(is_broad.sum()))

    # vertical intervals: groups of broad pulses; spacing between groups is the field period
    b = starts[is_broad]
    if len(b):
        grp = np.flatnonzero(np.diff(b) > 5 * period)
        firsts = np.r_[b[0], b[grp + 1]]
        counts = np.diff(np.r_[0, grp + 1, len(b)])
        out["broad_per_field"] = [int(c) for c in counts]
        if len(firsts) > 1:
            out["field_period"] = float(np.median(np.diff(firsts)) / fs)
            # where each vertical sync starts relative to the line grid: 0 and 0.5 alternate when interlaced
            out["vsync_line_phase"] = [float(((f - coef[1]) / period) % 1.0) for f in firsts]

    # colour burst: band-pass around the subcarrier, average the envelope over lines
    f_sc = 4.43361875e6 if (standard_hint or ("PAL" if abs(fs / period - 15625) < 40 else "NTSC")) == "PAL" else 3.579545e6
    if fs > 2.4 * f_sc:
        bp = signal.firwin(129, [f_sc - 0.6e6, f_sc + 0.6e6], pass_zero=False, fs=fs)
        cb = signal.fftconvolve(x, bp, mode="same")
        envb = np.abs(signal.hilbert(cb))
        w0, w1 = int(4.0e-6 * fs), int(9.6e-6 * fs)
        prof = np.zeros(w1 - w0)
        used = 0
        freqs = []
        for s in hs[2:400]:
            i = int(round(s))
            if i + w1 + 8 >= len(x):
                break
            seg = envb[i + w0:i + w1]
            if seg.max() < 0.08 * (blank - tip):
                continue
            prof += seg
            used += 1
            a, bb = int(5.7e-6 * fs), int(7.5e-6 * fs)
            y = cb[i + a:i + bb]
            spec = np.abs(np.fft.rfft(y * np.hanning(len(y)), 1 << 14))
            kk = int(np.argmax(spec))
            if 0 < kk < len(spec) - 1:
                y0, y1, y2 = spec[kk - 1], spec[kk], spec[kk + 1]
                den = y0 - 2 * y1 + y2
                freqs.append((kk + (0.5 * (y0 - y2) / den if den else 0.0)) * fs / (1 << 14))
        if used:
            prof /= used
            tt = np.arange(w0, w1) / fs
            on = prof > 0.5 * prof.max()
            out.update(burst_lines=used, burst_start=float(tt[on][0]), burst_duration=float(tt[on][-1] - tt[on][0]),
                       burst_amplitude=float(prof.max()), burst_freq=float(np.median(freqs)) if freqs else 0.0)

    # audio subcarriers
    fd, pd = signal.welch(x, fs=fs, nperseg=1 << 14, scaling="spectrum")
    for f0 in (6.0e6, 6.5e6):
        if f0 < 0.48 * fs:
            sel = (fd > f0 - 60e3) & (fd < f0 + 60e3)
            # peak deviation; 1.5 is the noise bandwidth of the Hann window in bins
            out[f"subcarrier_{f0 / 1e6:.1f}"] = float(np.sqrt(2.0 * pd[sel].sum() / 1.5))
    return out


def occupied_bandwidth(iq: np.ndarray, fs: float, fraction: float = 0.99) -> float:
    """Width of the band holding `fraction` of the power, Hz."""
    f, p = signal.welch(iq, fs=fs, nperseg=4096, return_onesided=False, detrend=False)
    f = np.fft.fftshift(f)
    p = np.fft.fftshift(p)
    cum = np.cumsum(p) / p.sum()
    lo = f[np.searchsorted(cum, 0.5 * (1 - fraction))]
    hi = f[min(np.searchsorted(cum, 1 - 0.5 * (1 - fraction)), len(f) - 1)]
    return float(hi - lo)
