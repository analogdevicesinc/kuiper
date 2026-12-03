"""FM front end: discriminator and frequency-domain filter bank.

One forward FFT of the discriminator output feeds every filter the decoder
needs (sync band, luma, chroma), each obtained with a small inverse FFT. The
filters are zero-phase, so the three outputs stay time-aligned.
"""
from __future__ import annotations

from typing import Optional, Tuple

import numpy as np
import scipy.fft as sfft
from scipy.ndimage import uniform_filter1d

_TWO_PI = 2.0 * np.pi
_WORKERS = 4


def discriminate(iq: np.ndarray, fs: float) -> np.ndarray:
    """Instantaneous frequency in Hz, same length as `iq` (float32)."""
    iq = np.asarray(iq)
    out = np.empty(len(iq), dtype=np.float32)
    p = iq[1:] * np.conj(iq[:-1])
    np.arctan2(p.imag, p.real, out=out[1:])
    out[0] = out[1] if len(out) > 1 else 0.0
    out *= np.float32(fs / _TWO_PI)
    return out


def _fast_len(n: int, multiple: int) -> int:
    """Smallest FFT-friendly length >= n that is a multiple of `multiple`."""
    return multiple * sfft.next_fast_len(int(np.ceil(n / multiple)), real=True)


_RESPONSES: dict = {}


def _cached(key, build):
    """Filter responses depend only on FFT length, rate and corners: build once."""
    r = _RESPONSES.get(key)
    if r is None:
        if len(_RESPONSES) > 24:
            _RESPONSES.clear()
        r = _RESPONSES[key] = build()
    return r


def raised_cosine(x: np.ndarray, flat: float, zero: float) -> np.ndarray:
    """1 for |x| <= flat, 0 for |x| >= zero, cosine roll-off between."""
    ax = np.abs(x)
    w = np.clip((ax - flat) / max(zero - flat, 1e-9), 0.0, 1.0)
    return (0.5 * (1.0 + np.cos(np.pi * w))).astype(np.float32)


def channelize(iq: np.ndarray, fs: float, target_fs: float = 20e6,
               half_bw: float = 8.0e6) -> Tuple[np.ndarray, float, float]:
    """Centre the FM carrier and band-limit (and decimate) a wide capture.

    Used when the capture is much wider than the signal (scan-style captures)
    or the signal sits far from the centre. Returns (iq, fs, shift_hz).
    """
    n = len(iq)
    decim = max(1, int(np.floor(fs / target_fs + 0.25)))
    # Carrier centre: median instantaneous frequency of a subsample.
    m = min(n, 1 << 18)
    f_c = float(np.median(discriminate(iq[:m], fs)))
    nf = _fast_len(n, decim)
    spec = sfft.fft(iq, n=nf, workers=_WORKERS)
    k_c = int(round(f_c * nf / fs))
    mlen = nf // decim
    half = mlen // 2
    rel = np.arange(-half, mlen - half)
    f_rel = rel * (fs / nf)
    limit = min(half_bw, 0.42 * fs / decim)
    win = raised_cosine(f_rel, limit, min(limit * 1.2, 0.5 * fs / decim))
    sub = np.zeros(mlen, dtype=np.complex64)
    sub[rel % mlen] = spec[(k_c + rel) % nf] * win
    out = sfft.ifft(sub, workers=_WORKERS) * np.float32(mlen / nf)
    n_out = int(np.ceil(n / decim))
    return out[:n_out].astype(np.complex64, copy=False), fs / decim, k_c * fs / nf


def _suppress_clicks(d: np.ndarray, iq: np.ndarray, fs: float, rel: float = 0.2) -> int:
    """Bridge discriminator samples taken while the carrier envelope collapsed.

    When the envelope passes near zero (FM threshold noise) the phase jumps
    and the discriminator emits a large spike. Those samples carry no
    information, so they are replaced by a straight line between their good
    neighbours. Only short dips relative to the local envelope are bridged: a
    longer stretch of low envelope is a fade (multipath attenuates whole
    ranges of instantaneous frequency, the sync tips for example), where the
    samples are noisy but still valid. Returns the number of samples bridged.
    """
    env2 = iq.real * iq.real + iq.imag * iq.imag
    local = uniform_filter1d(env2, size=max(9, int(3e-6 * fs)) | 1, mode="nearest")
    bad = env2 < (rel * rel) * local
    if not bad.any():
        return 0
    bad[1:] |= bad[:-1]                      # d[n] uses samples n and n-1
    edges = np.diff(np.concatenate(([0], bad.view(np.int8), [0])))
    start = np.flatnonzero(edges == 1)
    stop = np.flatnonzero(edges == -1)
    short = (stop - start) <= max(3, int(0.3e-6 * fs))
    if not short.any():
        return 0
    marks = np.zeros(len(bad) + 1, dtype=np.int32)
    marks[start[short]] = 1
    marks[stop[short]] -= 1
    bad = np.cumsum(marks[:-1]) > 0
    nbad = int(np.count_nonzero(bad))
    if nbad == 0 or nbad > 0.2 * len(d):     # nothing to do, or no carrier at all
        return 0
    idx = np.flatnonzero(bad)
    good = np.flatnonzero(~bad)
    d[idx] = np.interp(idx, good, d[good])
    return nbad


class Baseband:
    """FM-demodulated capture held in the frequency domain."""

    def __init__(self, iq: np.ndarray, fs: float, declick: bool = True):
        self.fs = float(fs)
        self.n = len(iq)
        d = discriminate(iq, fs)
        # Envelope ripple: about 0.05-0.1 for a clean FM signal, several tenths
        # when multipath notches part of the band, 0.52 for noise.
        env = np.abs(iq[:: max(1, self.n // 65536)])
        mean_env = float(env.mean()) if len(env) else 0.0
        self.envelope_cv = float(env.std() / mean_env) if mean_env > 0 else 0.0
        self.clicks = 0
        if declick and self.n > 64:
            self.clicks = _suppress_clicks(d, iq, fs)
        # Median removal keeps the zero padding from producing a large step.
        self.dc = float(np.median(d[:: max(1, len(d) // 65536)]))
        d -= np.float32(self.dc)
        self.nf = _fast_len(self.n, 16)
        self.spec = sfft.rfft(d, n=self.nf, workers=_WORKERS)
        self._freqs = {}

    def _f(self, nbins: int) -> np.ndarray:
        f = self._freqs.get(nbins)
        if f is None:
            f = (np.arange(nbins) * (self.fs / self.nf)).astype(np.float32)
            self._freqs[nbins] = f
        return f

    def lowpass(self, f_pass: float, f_stop: float, decim: int = 1,
                notch: Optional[Tuple[float, float, float]] = None,
                shape: Optional[np.ndarray] = None) -> np.ndarray:
        """Low-passed (optionally notched) baseband at fs/decim, in Hz.

        notch = (centre, flat_halfwidth, zero_halfwidth) removes a band, e.g.
        the colour subcarrier from luma. `shape` is an optional extra real
        frequency response sampled on the first m//2+1 FFT bins.
        """
        m = self.nf // decim
        nb = m // 2 + 1
        nyq = 0.5 * self.fs / decim
        f_stop = min(f_stop, 0.98 * nyq)
        f_pass = min(f_pass, 0.9 * f_stop)

        def build():
            f = self._f(nb)
            h = raised_cosine(f, f_pass, f_stop)
            if notch is not None:
                h = h * (1.0 - raised_cosine(f - notch[0], notch[1], notch[2]))
            h[-1] = 0.0
            return h

        h = _cached(("lp", self.nf, self.fs, decim, f_pass, f_stop, notch), build)
        if shape is not None:
            h = h * shape[:nb]
        y = sfft.irfft(self.spec[:nb] * h, n=m, workers=_WORKERS)
        y *= np.float32(m / self.nf)
        return y[: int(np.ceil(self.n / decim))]

    def band(self, f0: float, flat: float, zero: float, decim: int) -> Tuple[np.ndarray, float]:
        """Complex baseband of the band around `f0` at fs/decim.

        Returns (u, f_mix): u(t) = lowpass(x(t) * exp(-2j*pi*f_mix*t)), so a
        component a*cos(2*pi*f_mix*t + phi) comes out as (a/2)*exp(j*phi).
        """
        m = self.nf // decim
        k0 = int(round(f0 * self.nf / self.fs))
        half = m // 2

        def build():
            rel = np.arange(-half, m - half)
            idx = k0 + rel
            ok = (idx >= 0) & (idx < self.nf // 2 + 1)
            win = raised_cosine(rel * (self.fs / self.nf), flat, min(zero, 0.5 * self.fs / decim))
            return (rel[ok] % m), idx[ok], win[ok]

        dst, src, win = _cached(("band", self.nf, self.fs, decim, k0, flat, zero), build)
        sub = np.zeros(m, dtype=np.complex64)
        sub[dst] = self.spec[src] * win
        u = sfft.ifft(sub, workers=_WORKERS)
        u *= np.float32(m / self.nf)
        return u[: int(np.ceil(self.n / decim))], k0 * self.fs / self.nf


def pick_decim(fs: float, min_rate: float) -> int:
    """Largest power-of-two decimation (<= 16) that keeps fs/decim >= min_rate."""
    d = 1
    while d < 16 and fs / (d * 2) >= min_rate:
        d *= 2
    return d
