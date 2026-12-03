"""Confirm a sweep candidate by retuning onto it, and say what it is.

`classify(radio, candidate)` captures about 26 ms centred on the candidate
(narrow candidates get a 6.5 ms look first, which is enough to dismiss carriers
and short bursts) and measures, from that one capture:

* whether anything is there at all (aliases, images and spurs of strong
  signals in the sweep vanish when the receiver is centred on them);
* the duty cycle, from the in-band power of ~50 us time frames;
* the occupied (99 % power) band of the frames in which the signal is on;
* the envelope statistics (FM is constant-envelope, OFDM is noise-like) and
  how flat the spectrum is across the occupied band;
* line sync in the FM-demodulated baseband (`fpvscan.probe`), on the whole
  capture and on each half separately.

Analog video is reported only when the signal is continuous and all three
sync measurements agree on the same standard and line rate. Its reported
frequency is the time-average of the instantaneous frequency: video modulators
are AC coupled, so that average is the nominal carrier, whereas the spectrum
of FM video is lopsided and its peak sits somewhere else.

Power is in dBFS referred to 0 dB receiver gain (the sweep's reference); SNR is
the in-band power over the receiver noise in the occupied bandwidth.

The digital-video class is a heuristic: a continuous, wideband, noise-like,
flat-topped signal is what DJI, Walksnail and HDZero downlinks look like, but
so does any other continuous OFDM transmitter. The label says "probable".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

from .channels import nearest_channel
from .detect import Candidate, HANN_ENBW_BINS, _merge, _runs, _smooth, frame_psd, low_trace
from .probe import probe_video
from .types import Capture, Detection, KIND_ANALOG, KIND_DIGITAL, KIND_OTHER, VideoProbe

# Decision thresholds.
PRESENCE_DB = 5.0            # smoothed in-band PSD must exceed the floor by this much
CONTINUOUS_DUTY = 0.9        # analog video is always on
FADED_DUTY = 0.6             # ...but in a deep multipath fade its amplitude dips below the detection level
                             # part of the time; accepted only with strong line sync in every probe
DIGITAL_MIN_DUTY = 0.75      # a video downlink is on most of the time
DIGITAL_MIN_BW = 4e6
NOISE_LIKE_CV = 0.35         # envelope std/mean: ~0.1 FM, 0.52 Gaussian/OFDM
FLAT_DB = 9.0                # spread of the PSD across the occupied band for "flat-topped"
LINES_FRACTION = 0.8         # this much of the power in <= 8 spectral lines: carriers, not a modulated signal
NARROW_BW = 0.5e6
QUICK_BW = 3e6               # candidates narrower than this get a short first look
QUICK_N = 1 << 17
MIN_OTHER_PEAK_DB = 8.0      # anything that is not video must stand this far above the floor to be reported
WEAK_SCORE = 0.08            # sync score accepted when rate and sync shape are right in all three probes
RATE_AGREEMENT = 5e-4        # line rates of the two halves must agree this closely
WEAK_RATE_TOL = 3e-4         # and, for weak signals, match the standard this closely
PERIODIC_SCORE = 0.5         # line-rate periodicity that counts as video even when multipath has
                             # smeared the sync pulse's shape (non-video captures stay below 0.15)


@dataclass
class Measurement:
    """What one centred capture says about a candidate."""
    present: bool
    reason: str = ""
    fc: float = 0.0               # centre of the occupied band, Hz
    bw: float = 0.0               # 99 % power bandwidth of the on-frames, Hz
    f_lo: float = 0.0
    f_hi: float = 0.0
    power_db: float = -200.0      # on-power in the occupied band, dBFS referred to 0 dB gain
    snr_db: float = 0.0
    peak_excess_db: float = 0.0
    duty: float = 0.0
    envelope_cv: float = 0.0
    flatness_db: float = 0.0
    truncated: bool = False       # the signal runs off the edge of the capture
    off_centre: bool = False      # its centre is far from the capture centre: recentre before judging
    line_fraction: float = 0.0    # share of the in-band power held by up to 8 discrete spectral lines
    n_lines: int = 0
    carrier_hz: Optional[float] = None   # nominal FM carrier (mean instantaneous frequency), Hz
    probe: Optional[VideoProbe] = None
    probe_a: Optional[VideoProbe] = None
    probe_b: Optional[VideoProbe] = None
    analog: bool = False
    weak: bool = False
    sync_distorted: bool = False     # accepted on periodicity alone: the sync pulse shape test failed
    standard: Optional[str] = None
    gain: float = 0.0
    fs: float = 0.0
    details: dict = field(default_factory=dict)


def capture_params(bw: float, limits=None) -> Tuple[float, float, int]:
    """(fs, analog bandwidth, samples) for classifying a signal `bw` Hz wide."""
    if bw <= 12e6:
        fs, abw, n = 20e6, 18e6, 1 << 19        # 26 ms
    elif bw <= 24e6:
        fs, abw, n = 30.72e6, 28e6, 1 << 19     # 17 ms
    else:
        fs, abw, n = 61.44e6, 56e6, 1 << 20     # 17 ms
    if limits is not None:
        fs = min(fs, limits.fs_max)
        abw = min(abw, limits.bw_max)
        n = min(n, limits.max_samples)
    return fs, abw, n


def _bandlimit(iq: np.ndarray, fs: float, f_lo: float, f_hi: float, shift: float = 0.0) -> np.ndarray:
    """Keep [f_lo, f_hi] (Hz relative to the capture centre) with raised-cosine
    edges and move `shift` Hz to DC."""
    n = len(iq)
    spec = np.fft.fft(iq)
    f = np.fft.fftfreq(n, 1.0 / fs)
    edge = max(0.08 * (f_hi - f_lo), 50e3)
    g = np.clip((f - (f_lo - edge)) / edge, 0.0, 1.0) * np.clip(((f_hi + edge) - f) / edge, 0.0, 1.0)
    g = 0.5 - 0.5 * np.cos(np.pi * g)
    out = np.fft.ifft(spec * g)
    if shift:
        out = out * np.exp(-2j * np.pi * shift / fs * np.arange(n))
    return out.astype(np.complex64)


def _lobe(ex: np.ndarray, k: int, usable: np.ndarray, gap: int, min_level: float, drop: float = 30.0):
    """Contiguous stretch [a, b) reached from bin k that stays within `drop` dB
    of its own maximum and above `min_level`. If k sits on the skirt of a
    stronger neighbour the stretch moves over to that neighbour's main lobe."""
    pk = float(ex[k])
    a, b = k, k + 1
    for _ in range(4):
        level = max(min_level, pk - drop)
        for r0, r1 in _merge(_runs((ex > level) & usable), gap):
            if r0 <= k < r1:
                a, b = r0, r1
                break
        k_new = a + int(np.argmax(ex[a:b]))
        if ex[k_new] <= pk + 0.1:
            break
        k, pk = k_new, float(ex[k_new])
    return a, b


def _band99(sig: np.ndarray):
    """First and last index holding 99 % of the (noise-subtracted) power."""
    sig = np.clip(sig, 0.0, None)
    total = float(sig.sum())
    if total <= 0:
        return 0, len(sig) - 1
    cum = np.cumsum(sig) / total
    return int(np.searchsorted(cum, 0.005)), int(min(np.searchsorted(cum, 0.995), len(sig) - 1))


def measure(cap: Capture, bw_hint: float = 2e6, floor_dbhz: Optional[float] = None,
            sweep_gain: Optional[float] = None) -> Measurement:
    """Analyse a capture centred on a candidate.

    bw_hint      candidate bandwidth from the sweep; sets how far from the
                 centre a signal may sit and still count as this candidate
    floor_dbhz   receiver noise density from the sweep (dBFS/Hz referred to
                 0 dB gain), used for the SNR and when the capture is too full
                 of signal to show its own noise floor
    sweep_gain   gain the sweep measured that floor at
    """
    fs, gain = float(cap.fs), float(cap.gain)
    iq = np.asarray(cap.iq)
    nfft = 1024
    if len(iq) < 16 * nfft:
        return Measurement(present=False, reason="capture too short", gain=gain, fs=fs)
    rbw = fs / nfft
    enbw = HANN_ENBW_BINS
    p = frame_psd(iq, nfft)
    nfr = p.shape[0]
    f = (np.arange(nfft) - nfft // 2) * rbw
    usable = np.abs(f) <= 0.45 * fs
    k_s = max(int(round(300e3 / rbw)) | 1, 3)

    # Noise floor per bin (linear, dBFS at this gain).
    low = low_trace(p).astype(np.float64)
    # (taken inside +-0.4 fs: nearer the band edge the analog filter has rolled off)
    floor_bin = float(np.percentile(_smooth(low, 9)[np.abs(f) <= 0.4 * fs], 10))
    ref_bin = None
    if floor_dbhz is not None:
        ref_bin = 10.0 ** ((floor_dbhz + gain) / 10.0) * rbw * enbw
        # The capture's own floor is meaningless when the signal fills the band.
        # The receiver's noise referred to the input rises as the gain comes
        # down (by up to ~10 dB over the top 25 dB of gain, measured), so the
        # sweep's floor bounds this capture's floor from below, and from above
        # with a margin that depends on how far the gains are apart.
        if sweep_gain is not None and gain >= sweep_gain - 25.0:
            margin = 1.26 if gain >= sweep_gain - 6.0 else 10.0
            floor_bin = min(floor_bin, margin * ref_bin)
    floor_bin = max(floor_bin, 1e-30)

    # Where is the signal? Start from the time-averaged spectrum near the centre.
    w = float(min(max(0.5 * bw_hint + 0.5e6, 1e6), 0.45 * fs))
    inband = np.abs(f) <= w
    gap = max(int(0.6e6 / rbw), 1)
    s_all = _smooth(p.mean(axis=0).astype(np.float64), k_s)
    ex_all = 10.0 * np.log10(np.maximum(s_all, 1e-30) / floor_bin)
    idx_in = np.flatnonzero(inband)
    k0 = int(idx_in[np.argmax(ex_all[idx_in])])
    if ex_all[k0] < 3.0:
        return Measurement(present=False, reason="nothing above the noise on retune", gain=gain, fs=fs,
                           peak_excess_db=float(ex_all[k0]))
    a0, b0 = _lobe(ex_all, k0, usable, gap, min_level=3.0)
    j0, j1 = _band99(s_all[a0:b0] - floor_bin)
    m0 = max(int(0.3e6 / rbw), 1)
    sel = slice(max(a0 + j0 - m0, 0), min(a0 + j1 + 1 + m0, nfft))

    # Power in that band per time frame, and which frames have the signal on.
    p_t = p[:, sel].sum(axis=1).astype(np.float64)
    nb = sel.stop - sel.start
    noise_in = floor_bin * nb
    on_level = float(np.percentile(p_t, 99))
    # Frame power of pure noise scatters by 1/sqrt(bins); ask for clearly more.
    if on_level < noise_in * (1.12 + 4.0 / np.sqrt(nb)):
        return Measurement(present=False, reason="nothing above the noise on retune", gain=gain, fs=fs,
                           details={"on_over_noise_db": 10 * np.log10(max(on_level, 1e-30) / noise_in)})
    # Threshold halfway in dB between the noise and the on-level. A fixed few dB
    # below the on-level is not safe: multipath turns the FM of an analog video
    # signal into several dB of amplitude ripple.
    on = p_t > max(np.sqrt(noise_in * on_level), noise_in * (1.0 + 3.0 / np.sqrt(nb)))
    duty = float(on.mean())
    if on.sum() < 3:
        return Measurement(present=False, reason="only a transient on retune", duty=duty, gain=gain, fs=fs)

    # Occupied band of the frames in which it is on.
    s_on = _smooth(p[on].mean(axis=0).astype(np.float64), k_s)
    ex = 10.0 * np.log10(np.maximum(s_on, 1e-30) / floor_bin)
    k_pk = sel.start + int(np.argmax(ex[sel]))
    peak = float(ex[k_pk])
    if peak < PRESENCE_DB:
        return Measurement(present=False, reason="nothing above the noise on retune", duty=duty,
                           peak_excess_db=peak, gain=gain, fs=fs)
    a, b = _lobe(ex, k_pk, usable, gap, min_level=4.0)
    peak = float(ex[a:b].max())
    sig = np.clip(s_on[a:b] - floor_bin, 0.0, None)
    if float(sig.sum()) <= 0:
        return Measurement(present=False, reason="nothing above the noise on retune", gain=gain, fs=fs)
    j_lo, j_hi = _band99(sig)
    f_lo = float(f[a + j_lo] - 0.5 * rbw)
    f_hi = float(f[a + j_hi] + 0.5 * rbw)
    bw = max(f_hi - f_lo, rbw)
    f_mid = 0.5 * (f_lo + f_hi)
    truncated = bool(f[a] <= -0.45 * fs + 2 * rbw or f[b - 1] >= 0.45 * fs - 2 * rbw)
    off_centre = bool(abs(f_mid) > max(w, 0.5 * bw))

    power = float(sig[j_lo:j_hi + 1].sum()) / enbw
    # SNR is quoted against the noise of this capture, taken at the gain chosen
    # for this signal. The sweep's floor is only a stand-in when the signal
    # fills the capture and leaves no clear spectrum to measure the noise in:
    # the sweep hop may have run at a much lower gain (a strong neighbour) or
    # may itself have been full of this signal (a very narrow scan range).
    band_fill = bw / (0.8 * fs)
    noise_ref_bin = ref_bin if (ref_bin is not None and band_fill > 0.6) else floor_bin
    noise = noise_ref_bin * (bw / rbw) / enbw
    c0, c1 = a + j_lo, a + j_hi + 1
    q = max((c1 - c0) // 10, 0)
    core = ex[c0 + q:c1 - q] if c1 - c0 - 2 * q >= 3 else ex[c0:c1]
    flatness = float(np.percentile(core, 90) - np.percentile(core, 10)) if len(core) >= 3 else 0.0

    # Share of the power sitting in a few discrete spectral lines.
    resid = np.clip(p[on].mean(axis=0).astype(np.float64)[c0:c1] - floor_bin, 0.0, None)
    tot_lines = float(resid.sum())
    line_power, n_lines = 0.0, 0
    for _ in range(8):
        k = int(np.argmax(resid))
        chunk = float(resid[max(k - 2, 0):k + 3].sum())
        if chunk < 0.02 * tot_lines:
            break
        line_power += chunk
        n_lines += 1
        resid[max(k - 3, 0):k + 4] = 0.0
    line_fraction = line_power / tot_lines if tot_lines > 0 else 0.0

    # Envelope statistics of the band-limited signal while it is on.
    n_env = min(len(iq), 1 << 18)
    zb = _bandlimit(iq[:n_env], fs, f_lo - 0.3e6, f_hi + 0.3e6)
    on_s = np.repeat(on[: n_env // nfft], nfft)
    env = np.abs(zb[: len(on_s)])[on_s]
    envelope_cv = float(env.std() / env.mean()) if len(env) > 64 and env.mean() > 0 else 1.0

    m = Measurement(present=True, fc=cap.fc + f_mid, bw=bw, f_lo=cap.fc + f_lo, f_hi=cap.fc + f_hi,
                    power_db=10.0 * np.log10(max(power, 1e-30)) - gain,
                    snr_db=10.0 * np.log10(max(power, 1e-30) / max(noise, 1e-30)),
                    peak_excess_db=peak, duty=duty, envelope_cv=envelope_cv, flatness_db=flatness,
                    truncated=truncated, off_centre=off_centre, gain=gain, fs=fs,
                    line_fraction=line_fraction, n_lines=n_lines)

    # Line sync. Probe a band around the signal, on the whole capture and on each half.
    if bw >= 0.5e6 and duty >= 0.5:
        if fs > 21e6:
            shift = float(np.clip(f_mid, -0.3 * fs, 0.3 * fs))
            half = min(8e6, 0.45 * fs - abs(shift))
            pz = _bandlimit(iq, fs, shift - half, shift + half, shift=shift)
        else:
            shift, pz = 0.0, iq
        h = len(pz) // 2

        def probe(x):
            # max_samples=len(x): the probe's default cap would make the
            # whole-capture vote identical to the first-half vote.
            return probe_video(Capture(iq=x, fc=cap.fc + shift, fs=fs, bw=cap.bw, gain=gain),
                               max_samples=len(x))

        m.probe, m.probe_a, m.probe_b = probe(pz), probe(pz[:h]), probe(pz[h:])
        _decide_analog(m, shift_hz=shift, cap_fc=cap.fc)
    return m


def _decide_analog(m: Measurement, shift_hz: float, cap_fc: float) -> None:
    probes = [m.probe, m.probe_a, m.probe_b]
    if any(p is None for p in probes):
        return
    rates = [p.line_rate_hz for p in probes]
    stds = {p.details.get("nearest_standard") for p in probes}
    agree = abs(rates[1] - rates[2]) / max(rates[0], 1.0) < RATE_AGREEMENT
    strong = all(p.is_video for p in probes) and len(stds) == 1 and agree
    if m.duty < CONTINUOUS_DUTY and not (strong and m.duty >= FADED_DUTY):
        # Bursty signals are not video. The exception is a feed in a deep
        # frequency-selective fade: its envelope ripples with the picture and
        # dips under the "on" level, yet the whole capture and both halves still
        # show line sync at the exact rate, which no bursty signal does.
        return
    weak = (not strong and len(stds) == 1 and agree
            and all(p.score >= WEAK_SCORE for p in probes)
            and all(p.details.get("rate_ok") and p.details.get("sync_seen") for p in probes)
            and all(p.details.get("line_rate_error", 1.0) < WEAK_RATE_TOL for p in probes)
            and m.probe.details.get("lines_used", 0) >= 16)
    # A deep frequency-selective fade puts FM clicks on the sync tips, so the
    # folded line no longer shows one clean sync pulse and `is_video` fails,
    # while the baseband still repeats strongly at exactly the line rate over
    # many lines in the whole capture and in both halves. Nothing but video
    # does that: recorded Wi-Fi, Bluetooth and noise score below 0.15 here.
    periodic = (not strong and not weak and len(stds) == 1 and agree
                and m.duty >= CONTINUOUS_DUTY
                and all(p.score >= PERIODIC_SCORE for p in probes)
                and all(p.details.get("line_rate_error", 1.0) < WEAK_RATE_TOL for p in probes)
                and m.probe.details.get("lines_used", 0) >= 16)
    if not (strong or weak or periodic):
        return
    m.analog, m.weak, m.sync_distorted = True, weak, periodic
    m.standard = stds.pop()
    if strong or periodic:
        # AC-coupled FM: the mean instantaneous frequency is the nominal carrier.
        m.carrier_hz = cap_fc + shift_hz + m.probe.carrier_offset_hz


def _detection(m: Measurement) -> Detection:
    """Turn a measurement into a classified Detection."""
    fc, bw = m.fc, m.bw
    details = {
        "envelope_cv": round(m.envelope_cv, 3),
        "flatness_db": round(m.flatness_db, 1),
        "peak_excess_db": round(m.peak_excess_db, 1),
        "band_mhz": [round(m.f_lo / 1e6, 3), round(m.f_hi / 1e6, 3)],
        "capture_fs_msps": round(m.fs / 1e6, 2),
        "capture_gain_db": m.gain,
        "truncated": m.truncated,
        "line_fraction": round(m.line_fraction, 2),
    }
    if m.probe is not None:
        details.update({
            "sync_score": round(m.probe.score, 3),
            "sync_score_halves": [round(m.probe_a.score, 3), round(m.probe_b.score, 3)],
            "line_rate_hz": round(m.probe.line_rate_hz, 2),
            "polarity": m.probe.polarity,
            "sync_votes": [bool(q.is_video) for q in (m.probe, m.probe_a, m.probe_b)],
            "sync_pulse_seen": [bool(q.details.get("sync_seen")) for q in (m.probe, m.probe_a, m.probe_b)],
        })
        if m.sync_distorted:
            details["sync_pulse_distorted"] = True
    noise_like = m.envelope_cv >= NOISE_LIKE_CV
    flat = m.flatness_db <= FLAT_DB
    bw_txt = f"{bw / 1e6:.0f} MHz" if bw >= 1e6 else f"{bw / 1e3:.0f} kHz"

    if m.analog:
        if m.carrier_hz is not None:
            fc = m.carrier_hz
        score = m.probe.score
        conf = float(np.clip(0.6 + 0.4 * (score - 0.35) / 0.45, 0.6, 0.99))
        if m.weak:
            conf = float(np.clip(0.4 + score, 0.4, 0.6))
        if m.sync_distorted:
            conf = min(conf, 0.8)
        elif m.envelope_cv > 0.45:
            conf *= 0.85
        kind, standard = KIND_ANALOG, m.standard
        label = f"Analog FM video ({m.standard}{', weak' if m.weak else ''})"
        details["deviation_mhz"] = [round(m.probe.details["deviation_p1_hz"] / 1e6, 2),
                                    round(m.probe.details["deviation_p99_hz"] / 1e6, 2)]
    elif m.duty >= DIGITAL_MIN_DUTY and bw >= DIGITAL_MIN_BW and noise_like and flat:
        kind, standard = KIND_DIGITAL, None
        label = f"Probable digital video link (continuous OFDM-like, {bw_txt})"
        conf = float(np.clip(0.4 + 0.2 * (m.duty - DIGITAL_MIN_DUTY) / (1 - DIGITAL_MIN_DUTY), 0.4, 0.6))
    else:
        kind, standard = KIND_OTHER, None
        conf = float(np.clip(0.5 + m.peak_excess_db / 60.0, 0.5, 0.9))
        bursty = m.duty < DIGITAL_MIN_DUTY
        if m.line_fraction >= LINES_FRACTION or bw < NARROW_BW:
            details["narrowband"] = True
            what = "carrier" if m.n_lines <= 1 else f"{m.n_lines} discrete carriers"
            label = (f"Narrowband {what} ({bw_txt}" + (f", {100 * m.duty:.0f}% duty)" if bursty else ")"))
        elif bursty and bw >= 12e6:
            label = f"Wi-Fi or other bursty OFDM ({bw_txt}, {100 * m.duty:.0f}% duty)"
        elif bursty and bw < 3e6:
            label = f"Narrowband bursts ({bw_txt}, Bluetooth/telemetry-like, {100 * m.duty:.0f}% duty)"
        elif bursty:
            label = f"Bursty signal ({bw_txt}, {100 * m.duty:.0f}% duty)"
        elif not noise_like:
            label = f"Continuous constant-envelope signal, no video sync ({bw_txt})"
        else:
            label = f"Continuous signal, unclassified ({bw_txt})"

    ch, ch_fc = nearest_channel(fc)
    return Detection(fc=float(fc), bw=float(bw), power_db=float(m.power_db), snr_db=float(m.snr_db),
                     kind=kind, label=label, standard=standard, channel=ch, channel_fc=ch_fc,
                     confidence=conf, duty_cycle=float(m.duty), details=details)


def _gain_for(cand: Candidate) -> Optional[float]:
    """Gain that puts the candidate's on-power near -18 dBFS, from the sweep."""
    if not np.isfinite(cand.power_db):
        return None
    duty = float(np.clip(cand.duty_hint, 0.05, 1.0)) if not cand.continuous else 1.0
    on_power = cand.power_db - 10.0 * np.log10(duty)
    return float(np.clip(-18.0 - on_power, 0.0, 73.0))


def classify_ex(radio, candidate: Candidate, gain: Optional[float] = "auto", max_captures: int = 4):
    """Like `classify`, but also returns a dict saying why a candidate was rejected."""
    from .scan import capture_checked, clipped_fraction, gain_request

    limits = getattr(radio, "limits", None)
    fs, abw, n = capture_params(candidate.bw, limits)
    fc = float(candidate.fc)
    if limits is not None:
        fc = min(max(fc, limits.fc_min), limits.fc_max)
    g = _gain_for(candidate) if gain == "auto" else gain
    sweep_gain = candidate.details.get("sweep_gain") if candidate.details else None
    m = Measurement(present=False, reason="no capture")
    recentred = False
    # Narrow candidates are mostly carriers and short bursts. A quarter-length
    # look settles those; anything that might be a modulated signal gets the
    # full-length capture afterwards.
    quick = candidate.bw < QUICK_BW and n > QUICK_N
    for attempt in range(max_captures):
        last = attempt == max_captures - 1
        cap = capture_checked(radio, fc, fs, abw, QUICK_N if quick else n,
                              None if g is None else gain_request(g, fc))
        frac = clipped_fraction(cap)
        peak = float(np.percentile(np.abs(cap.iq[: 1 << 16]), 99.9)) if len(cap.iq) else 0.0
        if not last and g is not None and frac > 1e-3 and cap.gain > 0:
            g = max(cap.gain - 10.0, 0.0)          # too hot: something stronger is in the passband
            continue
        m = measure(cap, bw_hint=candidate.bw, floor_dbhz=candidate.floor_dbhz, sweep_gain=sweep_gain)
        m.details["clipped_fraction"] = frac
        can_recentre = (not last and not recentred
                        and (limits is None or limits.fc_min <= m.fc <= limits.fc_max))
        if m.present and (m.off_centre or abs(m.fc - fc) > 0.1 * fs) and can_recentre:
            fc, recentred = float(m.fc), True       # centre properly before deciding
            continue
        if m.present and m.off_centre:
            m.present, m.reason = False, "belongs to a neighbouring signal"
        if last:
            break
        if m.present and g is not None and peak < 40.0 and m.duty > 0.5 and cap.gain < 60.0:
            g = cap.gain + 12.0                     # too few ADC counts to judge: once more with more gain
            continue
        if quick and m.present and not (m.line_fraction >= LINES_FRACTION or m.bw < NARROW_BW or m.duty < 0.5):
            quick = False                           # a modulated, mostly-on signal: look properly
            continue
        break
    if not m.present:
        return None, {"reason": m.reason, "gain": m.gain, **m.details}
    det = _detection(m)
    if det.kind != KIND_ANALOG and m.peak_excess_db < MIN_OTHER_PEAK_DB:
        return None, {"reason": "too weak to classify", "measurement": m}
    if det.kind == KIND_DIGITAL:
        # A busy Wi-Fi link can fill one capture. Call it a continuous link only
        # if the sweep saw it continuous too and a second look agrees.
        m2 = None
        if candidate.continuous:
            cap2 = capture_checked(radio, fc, fs, abw, n, None if g is None else gain_request(g, fc))
            m2 = measure(cap2, bw_hint=candidate.bw, floor_dbhz=candidate.floor_dbhz, sweep_gain=sweep_gain)
        if m2 is None or not m2.present or _detection(m2).kind != KIND_DIGITAL:
            m.duty = min(m.duty, DIGITAL_MIN_DUTY - 0.01,
                         m2.duty if (m2 is not None and m2.present) else candidate.duty_hint)
            det = _detection(m)
            det.details["continuous_in_one_look_only"] = True
    return det, {"measurement": m}


def classify(radio, candidate: Candidate) -> Optional[Detection]:
    """Retune onto `candidate`, measure it and return a `Detection`, or None
    if nothing is there when the receiver is centred on it (an alias, image or
    spur of another signal, or a transient that has gone)."""
    det, _ = classify_ex(radio, candidate)
    return det


def drop_aliases(dets: List[Detection], margin_db: float = 20.0, tol_hz: float = 1.5e6):
    """Remove analog-video detections that are sampling aliases of a stronger one.

    A strong transmitter that lies a multiple of the capture sample rate away
    from the receiver's centre frequency folds back onto it through the
    decimation filters, a few tens of dB down, and the fold carries the
    picture's sync with it. So a much weaker video of the same standard exactly
    k x fs from a strong one is not a second transmitter.
    Returns (kept, dropped).
    """
    analog = [d for d in dets if d.kind == KIND_ANALOG]
    kept, dropped = [], []
    for d in dets:
        fs = float(d.details.get("capture_fs_msps", 0.0)) * 1e6
        ghost = False
        if d.kind == KIND_ANALOG and fs > 0:
            for o in analog:
                if o is d or o.standard != d.standard or o.power_db < d.power_db + margin_db:
                    continue
                k = round((d.fc - o.fc) / fs)
                if k != 0 and abs((d.fc - o.fc) - k * fs) < tol_hz:
                    ghost = True
                    break
        (dropped if ghost else kept).append(d)
    return kept, dropped


def merge_detections(dets: List[Detection]) -> List[Detection]:
    """Drop duplicates: detections whose centres lie inside one another's band."""
    rank = {KIND_ANALOG: 0, KIND_DIGITAL: 1, KIND_OTHER: 2}
    out: List[Detection] = []
    for d in sorted(dets, key=lambda d: (rank.get(d.kind, 2), -d.confidence, -d.power_db)):
        if any(abs(d.fc - o.fc) < 0.5 * max(d.bw, o.bw, 1e6) for o in out):
            continue
        out.append(d)
    return out
