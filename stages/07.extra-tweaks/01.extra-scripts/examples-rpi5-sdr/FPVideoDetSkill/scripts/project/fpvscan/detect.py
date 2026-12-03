"""Find candidate signals in a stitched sweep spectrum.

A candidate is a stretch of spectrum standing above the local noise floor. It
is only a candidate: strong signals leave aliases, images and spurs in the
sweep, so each one has to be confirmed by retuning onto it (`classify`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

from .types import Spectrum

HANN_ENBW_BINS = 1.5          # noise bandwidth of the Hann window, in bins


@dataclass
class Candidate:
    """A stretch of the sweep spectrum that stands above the noise floor."""
    fc: float                 # centre of the occupied band, Hz
    bw: float                 # occupied (99 % power) bandwidth, Hz
    f_lo: float
    f_hi: float
    power_db: float           # in-band power, same reference as Spectrum.psd_db
    snr_db: float             # in-band power over the noise power in the same bandwidth
    peak_db: float            # highest smoothed PSD above the local floor, dB
    floor_db: float           # local noise floor per bin, same reference as Spectrum.psd_db
    floor_dbhz: float         # local noise density, dB/Hz
    continuous: bool = True   # on for (nearly) the whole sweep dwell
    duty_hint: float = 1.0    # on-fraction during the sweep dwell
    peak_power_db: float = 0.0    # in-band power of the max-hold trace (bounds the burst power)
    details: dict = field(default_factory=dict)


def segments(freqs: np.ndarray):
    """Index ranges [i0, i1) of the contiguous stretches of a frequency axis."""
    if len(freqs) == 0:
        return []
    if len(freqs) == 1:
        return [(0, 1)]
    df = np.diff(freqs)
    rbw = float(np.median(df))
    cuts = np.flatnonzero(df > 1.5 * rbw) + 1
    edges = np.concatenate(([0], cuts, [len(freqs)]))
    return [(int(a), int(b)) for a, b in zip(edges[:-1], edges[1:]) if b > a]


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    """Moving average of width k (odd), edges handled by reflection."""
    if k <= 1 or len(x) < k:
        return x.astype(np.float64)
    pad = k // 2
    xp = np.pad(x.astype(np.float64), pad, mode="reflect")
    c = np.cumsum(np.concatenate(([0.0], xp)))
    return (c[k:] - c[:-k]) / k


def _rolling_percentile(x: np.ndarray, win: int, q: float) -> np.ndarray:
    """Percentile of x in a sliding window, evaluated on a coarse grid and interpolated."""
    n = len(x)
    if n <= win:
        return np.full(n, np.percentile(x, q))
    step = max(win // 8, 1)
    centres = np.arange(0, n, step)
    vals = np.empty(len(centres))
    for j, c in enumerate(centres):
        a = max(0, min(c - win // 2, n - win))
        vals[j] = np.percentile(x[a:a + win], q)
    return np.interp(np.arange(n), centres, vals)


def estimate_floor(freqs: np.ndarray, psd_db: np.ndarray, window_hz: float = 80e6,
                   percentile: float = 15.0) -> np.ndarray:
    """Per-bin noise floor from the spectrum alone (used when the sweep did not
    supply one): a low percentile in a wide sliding window, per contiguous segment."""
    floor = np.empty(len(freqs))
    for i0, i1 in segments(freqs):
        seg = psd_db[i0:i1]
        rbw = float(np.median(np.diff(freqs[i0:i1]))) if i1 - i0 > 1 else 1.0
        win = int(max(window_hz / rbw, 16))
        sm = 10.0 * np.log10(np.maximum(_smooth(10.0 ** (seg / 10.0), 9), 1e-30))
        floor[i0:i1] = _rolling_percentile(sm, win, percentile)
    return floor


def _runs(mask: np.ndarray):
    """[start, stop) of each run of True."""
    if not mask.any():
        return []
    d = np.diff(mask.astype(np.int8))
    starts = list(np.flatnonzero(d == 1) + 1)
    stops = list(np.flatnonzero(d == -1) + 1)
    if mask[0]:
        starts.insert(0, 0)
    if mask[-1]:
        stops.append(len(mask))
    return list(zip(starts, stops))


def _merge(runs, max_gap: int):
    out = []
    for a, b in runs:
        if out and a - out[-1][1] <= max_gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _split_lobes(ex: np.ndarray, a: int, b: int, thr: float, drop: float, prominence: float,
                 max_gap: int, depth: int = 0):
    """Split the run [a, b) into lobes.

    The strongest peak claims the contiguous stretch within `drop` dB of it.
    What is left on either side is the skirt of that signal unless it contains
    a bump that rises `prominence` dB above the level where it meets the lobe;
    such bumps are split off recursively.
    """
    if b - a < 1:
        return []
    k = a + int(np.argmax(ex[a:b]))
    peak = ex[k]
    if peak < thr:
        return []
    level = max(thr, peak - drop)
    mask = ex[a:b] > level
    lobe = None
    for r0, r1 in _merge(_runs(mask), max_gap):
        if a + r0 <= k < a + r1:
            lobe = (a + r0, a + r1)
            break
    if lobe is None:
        lobe = (k, k + 1)
    out = [lobe]
    if depth >= 6:
        return out
    for s0, s1, edge in ((a, lobe[0], lobe[0] - 1), (lobe[1], b, lobe[1])):
        if s1 - s0 < 2:
            continue
        edge_level = ex[min(max(edge, a), b - 1)]
        sub_peak = float(ex[s0:s1].max())
        if sub_peak >= thr and sub_peak - edge_level >= prominence:
            # only what stands above the skirt belongs to the bump
            sub_thr = max(thr, edge_level + 0.5 * prominence)
            for r0, r1 in _merge(_runs(ex[s0:s1] > sub_thr), max_gap):
                out += _split_lobes(ex, s0 + r0, s0 + r1, sub_thr, drop, prominence, max_gap, depth + 1)
    return out


def find_candidates(spectrum: Spectrum, threshold_db: float = 5.0, min_bw_hz: float = 150e3,
                    merge_gap_hz: float = 1.5e6, drop_db: float = 28.0, prominence_db: float = 6.0,
                    max_candidates: int = 16) -> List[Candidate]:
    """Candidate signals in a sweep, continuous ones first, strongest first.

    Works on any `Spectrum`. If the spectrum carries a per-bin `floor_db`
    (as `Scanner.sweep` produces) it is used; otherwise the floor is estimated
    from the spectrum itself.
    """
    freqs = np.asarray(spectrum.freqs, dtype=np.float64)
    psd_db = np.asarray(spectrum.psd_db, dtype=np.float64)
    if len(freqs) < 8:
        return []
    floor_db = getattr(spectrum, "floor_db", None)
    if floor_db is None or len(floor_db) != len(freqs):
        floor_db = estimate_floor(freqs, psd_db)
    floor_db = np.asarray(floor_db, dtype=np.float64)
    enbw = float(getattr(spectrum, "enbw_bins", HANN_ENBW_BINS) or HANN_ENBW_BINS)
    has_min = spectrum.psd_min_db is not None and len(spectrum.psd_min_db) == len(freqs)
    has_max = spectrum.psd_max_db is not None and len(spectrum.psd_max_db) == len(freqs)
    gain_db = getattr(spectrum, "gain_db", None)
    if gain_db is not None and len(gain_db) != len(freqs):
        gain_db = None
    band_duty = getattr(spectrum, "band_duty", None)
    if not callable(band_duty):
        band_duty = None

    out: List[Candidate] = []
    for i0, i1 in segments(freqs):
        f = freqs[i0:i1]
        if len(f) < 8:
            continue
        rbw = float(np.median(np.diff(f)))
        fl_db = floor_db[i0:i1]
        fl_lin = 10.0 ** (fl_db / 10.0)
        mean_lin = 10.0 ** (psd_db[i0:i1] / 10.0)
        k_s = max(int(round(300e3 / rbw)) | 1, 3)
        ex_mean = 10.0 * np.log10(np.maximum(_smooth(mean_lin, k_s), 1e-30)) - fl_db
        if has_min:
            min_lin = 10.0 ** (np.asarray(spectrum.psd_min_db[i0:i1], dtype=np.float64) / 10.0)
            ex_min = 10.0 * np.log10(np.maximum(_smooth(min_lin, max(k_s, 9)), 1e-30)) - fl_db
        else:
            min_lin = mean_lin
            ex_min = ex_mean
        max_lin = 10.0 ** (np.asarray(spectrum.psd_max_db[i0:i1], dtype=np.float64) / 10.0) if has_max else mean_lin

        ex = np.maximum(ex_mean, ex_min + 1.0) if has_min else ex_mean
        gap = max(int(merge_gap_hz / rbw), 1)
        lobes = []
        for a, b in _merge(_runs(ex > threshold_db), gap):
            lobes += _split_lobes(ex, a, b, threshold_db, drop_db, prominence_db, gap)

        for a, b in lobes:
            width = (b - a) * rbw
            peak = float(ex[a:b].max())
            if width < min_bw_hz:
                continue
            if width < 1e6 and peak < 10.0:      # narrow and weak: spur or noise peak
                continue
            sig = np.clip(mean_lin[a:b] - fl_lin[a:b], 0.0, None)
            total = float(sig.sum())
            if total <= 0:
                continue
            cum = np.cumsum(sig) / total
            j_lo = int(np.searchsorted(cum, 0.005))
            j_hi = int(min(np.searchsorted(cum, 0.995), b - a - 1))
            f_lo = float(f[a + j_lo] - 0.5 * rbw)
            f_hi = float(f[a + j_hi] + 0.5 * rbw)
            bw = max(f_hi - f_lo, rbw)
            c0, c1 = a + j_lo, a + j_hi + 1
            floor_bin = float(np.mean(fl_lin[c0:c1]))
            power = float(sig[j_lo:j_hi + 1].sum()) / enbw
            noise = floor_bin * (bw / rbw) / enbw
            # How much of the dwell was it on? Best from the band's total power
            # per time frame, if the sweep kept that; otherwise from how much of
            # the signal survives in the low-percentile trace (poor for FM).
            duty = band_duty(f_lo, f_hi) if band_duty is not None else None
            if duty is not None:
                continuous = duty >= 0.9
            elif has_min:
                core_min = float(np.median(ex_min[c0:c1]))
                cont_sig = float(np.clip(min_lin[c0:c1] - fl_lin[c0:c1], 0.0, None).sum())
                duty = float(np.clip(cont_sig / max(float(sig[j_lo:j_hi + 1].sum()), 1e-30), 0.0, 1.0))
                continuous = core_min > 3.0
            else:
                duty, continuous = 1.0, True
            peak_power = float(max_lin[c0:c1].sum()) / enbw
            out.append(Candidate(
                fc=0.5 * (f_lo + f_hi), bw=bw, f_lo=f_lo, f_hi=f_hi,
                power_db=10.0 * np.log10(max(power, 1e-30)),
                snr_db=10.0 * np.log10(max(power, 1e-30) / max(noise, 1e-30)),
                peak_db=peak,
                floor_db=10.0 * np.log10(floor_bin),
                floor_dbhz=10.0 * np.log10(floor_bin / (enbw * rbw)),
                continuous=bool(continuous),
                duty_hint=float(duty),
                peak_power_db=10.0 * np.log10(max(peak_power, 1e-30)),
                details={"lobe_lo": float(f[a]), "lobe_hi": float(f[b - 1]),
                         "sweep_gain": None if gain_db is None else float(gain_db[i0 + (c0 + c1) // 2])},
            ))

    out.sort(key=lambda c: (not c.continuous, -c.snr_db))
    return out[:max_candidates]


def floor_of(spectrum: Spectrum) -> Optional[np.ndarray]:
    """Per-bin noise floor of a spectrum (supplied by the sweep, or estimated)."""
    fl = getattr(spectrum, "floor_db", None)
    if fl is not None and len(fl) == len(spectrum.freqs):
        return np.asarray(fl)
    if len(spectrum.freqs) < 8:
        return None
    return estimate_floor(np.asarray(spectrum.freqs), np.asarray(spectrum.psd_db))


def frame_psd(iq: np.ndarray, nfft: int = 1024, dc_notch: int = 2) -> np.ndarray:
    """Time-resolved power spectrum: array [frames, nfft] of per-bin power
    relative to ADC full scale (a full-scale CW reads 1.0), fftshifted,
    Hann-windowed, non-overlapping frames. The LO-leakage bins at DC are
    replaced by their neighbours."""
    from .radio import ADC_FULL_SCALE

    nfr = len(iq) // nfft
    if nfr < 1:
        raise ValueError("capture shorter than one FFT frame")
    w = np.hanning(nfft).astype(np.float32)
    x = np.asarray(iq[: nfr * nfft]).reshape(nfr, nfft) * w
    spec = np.fft.fftshift(np.fft.fft(x, axis=1), axes=1)
    p = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    p *= np.float32(1.0 / (float(w.sum()) ** 2 * ADC_FULL_SCALE ** 2))
    if dc_notch > 0:
        c = nfft // 2
        side = 0.5 * (p[:, c - dc_notch - 1] + p[:, c + dc_notch + 1])
        p[:, c - dc_notch:c + dc_notch + 1] = side[:, None]
    return p


def low_trace(p: np.ndarray, q: float = 25.0) -> np.ndarray:
    """Low percentile over time of a frame PSD, scaled so that it equals the
    mean for stationary noise (periodogram bins are exponentially distributed).
    Bursts shorter than (1 - q/100) of the dwell do not show in it."""
    return np.percentile(p, q, axis=0) / (-np.log(1.0 - q / 100.0))
