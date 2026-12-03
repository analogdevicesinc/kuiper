"""Timing-aided reference decoder, for checking the generator against itself.

This is not a receiver: it is told exactly when the frame starts and what the
clock error is, so it does no sync recovery at all. It exists so that tests can
prove that the picture put into the encoder (and through the FM modulator)
comes back out, independently of the real decoder in `fpvscan.demod`.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from .video import get_standard


def fm_demodulate(iq: np.ndarray, fs: float) -> np.ndarray:
    """Instantaneous frequency in Hz, same length as `iq` (first sample repeated)."""
    d = np.angle(iq[1:] * np.conj(iq[:-1])).astype(np.float32) * np.float32(fs / (2 * np.pi))
    return np.concatenate([d[:1], d])


def oracle_decode(composite: np.ndarray, fs: float, standard="NTSC", t0: float = 0.0,
                  frame: int = 0, ppm: float = 0.0, colour: bool = True) -> np.ndarray:
    """Decode one frame from a composite waveform (IRE) with known timing.

    Sample k of `composite` was taken at t0 + k/fs on the time axis used by
    `CompositeEncoder.render`; `frame` selects which frame to cut out. Returns
    RGB uint8 of the active picture (same shape as `reference_picture`).
    """
    s = get_standard(standard)
    W, H = s.active_size
    rate = 1.0 + ppm * 1e-6
    x = np.asarray(composite, dtype=np.float64)
    n = len(x)
    tt = (t0 + np.arange(n) / fs) * rate                      # source time of every sample

    # luminance: remove the chroma band with a low-pass below the subcarrier
    f_lp = 0.75 * s.fsc if colour else min(0.45 * fs, 1.2 * s.luma_bw)
    taps = signal.firwin(127, f_lp, fs=fs)
    luma = signal.fftconvolve(x, taps, mode="same")
    if colour:
        ph = 2 * np.pi * ((s.fsc * tt) % 1.0)
        tc = signal.firwin(127, 1.2e6, fs=fs)
        u = signal.fftconvolve(2.0 * x * np.sin(ph), tc, mode="same")
        v = signal.fftconvolve(2.0 * x * np.cos(ph), tc, mode="same")

    t_act = s.t_active_end - s.t_active_start
    px_t = s.t_active_start + (np.arange(W) + 0.5) * (t_act / W)
    rows = np.arange(H)
    line = np.where(rows % 2 == 0, s.first_line_f1 - 1 + rows // 2, s.first_line_f2 - 1 + rows // 2)
    t_pix = frame * s.frame_period + line[:, None] * s.line_period + px_t[None, :]   # source time
    k = (t_pix / rate - t0) * fs                                                      # sample index
    k = np.clip(k, 0, n - 2)
    i = k.astype(np.int64)
    fr = k - i

    def pick(a):
        return a[i] * (1 - fr) + a[i + 1] * fr

    gain = s.white_ire - s.setup_ire
    yy = (pick(luma) - s.setup_ire) / gain
    if colour:
        uu = pick(u) / gain
        vv = pick(v) / gain
        if s.pal:
            sw = np.where(((frame * s.lines + line) & 1) == 0, 1.0, -1.0)
            vv = vv * sw[:, None]
        b = yy + uu / 0.492111
        r = yy + vv / 0.877283
        g = (yy - 0.299 * r - 0.114 * b) / 0.587
        rgb = np.stack([r, g, b], axis=-1)
    else:
        rgb = np.repeat(yy[:, :, None], 3, axis=2)
    return np.clip(np.round(rgb * 255.0), 0, 255).astype(np.uint8)
