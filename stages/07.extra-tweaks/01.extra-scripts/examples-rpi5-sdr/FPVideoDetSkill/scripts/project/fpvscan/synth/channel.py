"""Channel impairments for complex baseband signals."""
from __future__ import annotations

from typing import Optional

import numpy as np

_BLOCK = 4096


def phasor(n: int, f_norm: float, phase0: float = 0.0) -> np.ndarray:
    """exp(j 2 pi (phase0 + f_norm k)) for k < n as complex64, without accumulating error.

    `f_norm` is frequency / sample rate, `phase0` is in cycles.
    """
    n = int(n)
    base = np.exp(2j * np.pi * f_norm * np.arange(min(n, _BLOCK)))
    if n <= _BLOCK:
        return (base * np.exp(2j * np.pi * phase0)).astype(np.complex64)
    nb = -(-n // _BLOCK)
    starts = np.exp(2j * np.pi * ((phase0 + f_norm * _BLOCK * np.arange(nb)) % 1.0))
    return (starts[:, None] * base[None, :]).astype(np.complex64).reshape(-1)[:n]


def frequency_shift(iq: np.ndarray, fs: float, f_off: float, phase0: float = 0.0) -> np.ndarray:
    """Shift `iq` up by `f_off` Hz (carrier frequency offset)."""
    if f_off == 0.0 and phase0 == 0.0:
        return np.asarray(iq, dtype=np.complex64)
    return (np.asarray(iq, dtype=np.complex64) * phasor(len(iq), f_off / fs, phase0)).astype(np.complex64)


def awgn(iq: np.ndarray, snr_db: float, rng: Optional[np.random.Generator] = None,
         signal_power: Optional[float] = None) -> np.ndarray:
    """Add white Gaussian noise so that signal power / noise power = `snr_db`
    over the full sample-rate bandwidth."""
    rng = rng or np.random.default_rng()
    iq = np.asarray(iq, dtype=np.complex64)
    p = float(np.mean(np.abs(iq) ** 2)) if signal_power is None else float(signal_power)
    sigma = np.sqrt(p / 10 ** (snr_db / 10.0) / 2.0)
    noise = rng.standard_normal(2 * len(iq), dtype=np.float32).view(np.complex64)
    return iq + noise * np.float32(sigma)


def clock_offset(iq: np.ndarray, ppm: float) -> np.ndarray:
    """Resample as if the source clock ran `ppm` parts per million fast
    (linear interpolation; same length). For video prefer the encoder's own
    `ppm` argument, which is exact."""
    iq = np.asarray(iq, dtype=np.complex64)
    if ppm == 0.0:
        return iq
    pos = np.arange(len(iq), dtype=np.float64) * (1.0 + ppm * 1e-6)
    np.minimum(pos, len(iq) - 1.001, out=pos)
    i = pos.astype(np.int64)
    fr = (pos - i).astype(np.float32)
    return (iq[i] * (1.0 - fr) + iq[i + 1] * fr).astype(np.complex64)


def fading(iq: np.ndarray, fs: float, depth_db: float, rate_hz: float = 5.0, t0: float = 0.0,
           phase: float = 0.0) -> np.ndarray:
    """Slow amplitude fading: gain swings +/- depth_db/2 sinusoidally at `rate_hz`."""
    iq = np.asarray(iq, dtype=np.complex64)
    if depth_db <= 0.0:
        return iq
    step = 256
    tk = t0 + np.arange(0, len(iq) + step, step) / fs
    g = 10 ** ((0.5 * depth_db / 20.0) * np.sin(2 * np.pi * (rate_hz * tk + phase)))
    gain = np.interp(np.arange(len(iq)), np.arange(0, len(iq) + step, step), g).astype(np.float32)
    return iq * gain


def multipath(iq: np.ndarray, fs: float, delay_s: float, rel_amp: float, phase: float = 0.0) -> np.ndarray:
    """Add one echo: iq(t) + rel_amp * exp(j 2 pi phase) * iq(t - delay_s).

    On wideband FM this produces the frequency-dependent amplitude ripple seen
    on real indoor links.
    """
    iq = np.asarray(iq, dtype=np.complex64)
    if rel_amp <= 0.0:
        return iq
    d = delay_s * fs
    m = int(np.floor(d))
    mu = np.float32(d - m)
    pad = np.concatenate([np.repeat(iq[:1], m + 1), iq])
    echo = pad[1:1 + len(iq)] * (1.0 - mu) + pad[:len(iq)] * mu
    return (iq + echo * np.complex64(rel_amp * np.exp(2j * np.pi * phase))).astype(np.complex64)
