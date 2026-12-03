"""Synthetic radio for the scanner tests, plus sanity checks of the fakes.

`FakeRadio` renders a small scene of emitters into Captures the way the Pluto
front end would deliver them: receiver noise that scales with gain, clipping,
an LO-leakage spike, an IQ image, and aliases of strong emitters that lie
outside the Nyquist band. It is deliberately independent of `fpvscan.synth`
(the simulator proper): these tests only need signals with the right
statistics, not pictures.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np

from fpvscan.types import Capture, RadioLimits

FULL_SCALE = 2047.0
NOISE_DBFS_HZ = -171.5        # receiver noise density referred to 0 dB gain (as measured on the Pluto at 5.8 GHz)
LINE_RATE = {"NTSC": 15734.264, "PAL": 15625.0}
LINES_PER_FIELD = {"NTSC": 262, "PAL": 312}


def video_baseband(t: np.ndarray, standard: str = "NTSC", pattern: int = 0) -> np.ndarray:
    """Composite video in IRE (sync -40, blanking 0, white 100) at times t (s).
    Non-interlaced, simplified vertical sync, a bar pattern that changes down
    the picture. Good enough for sync statistics, not a broadcast signal."""
    T = 1.0 / LINE_RATE[standard]
    line = np.floor(t / T).astype(np.int64)
    ph = t - line * T                       # time into the line
    lf = line % LINES_PER_FIELD[standard]   # line within the field
    v = np.zeros(len(t), dtype=np.float32)
    active = (ph > 10.5e-6) & (ph < T - 1.5e-6)
    x = (ph - 10.5e-6) / (T - 12e-6)        # 0..1 across the active line
    bars = np.floor(x * 8)
    lum = 12.5 * ((bars * (3 + pattern) + lf // 40) % 8) + 7.5
    v[active] = lum[active].astype(np.float32)
    v[ph < 4.7e-6] = -40.0                  # horizontal sync
    vs = lf < 3                             # vertical sync: broad pulses with serrations
    half = ph % (T / 2)
    v[vs] = np.where(half[vs] < T / 2 - 4.7e-6, -40.0, 0.0)
    blank = (lf >= 3) & (lf < 20)
    v[blank & (ph >= 4.7e-6)] = 0.0
    return v


_MEAN_IRE = {}


def _mean_ire(standard: str, pattern: int) -> float:
    """Average level of the test picture over one field."""
    key = (standard, pattern)
    if key not in _MEAN_IRE:
        field = LINES_PER_FIELD[standard] / LINE_RATE[standard]
        t = np.arange(int(field * 4e6)) / 4e6
        _MEAN_IRE[key] = float(video_baseband(t, standard, pattern).mean())
    return _MEAN_IRE[key]


def fm_video(n: int, fs: float, t0: float = 0.0, standard: str = "NTSC", pattern: int = 0,
             deviation_hz_per_ire: float = 5.3e6 / 140.0, invert: bool = False,
             audio_hz: Optional[float] = 6.5e6) -> np.ndarray:
    """Unit-amplitude complex envelope of an FM video transmitter (AC coupled)."""
    t = t0 + np.arange(n) / fs
    v = video_baseband(t, standard, pattern)
    f = deviation_hz_per_ire * (v - _mean_ire(standard, pattern))   # zero-mean: the modulator is AC coupled
    if invert:
        f = -f
    if audio_hz and fs > 2.2 * audio_hz:
        f = f + 0.4e6 * np.cos(2 * np.pi * audio_hz * t)
    phase = 2 * np.pi * np.cumsum(f) / fs
    return np.exp(1j * phase).astype(np.complex64)


def ofdm_like(n: int, fs: float, bw: float, rng: np.random.Generator) -> np.ndarray:
    """Unit-power band-limited Gaussian noise: the statistics of an OFDM signal."""
    spec = rng.standard_normal(n) + 1j * rng.standard_normal(n)
    f = np.fft.fftfreq(n, 1.0 / fs)
    spec[np.abs(f) > bw / 2] = 0.0
    x = np.fft.ifft(spec)
    x /= np.sqrt(np.mean(np.abs(x) ** 2))
    return x.astype(np.complex64)


def burst_gate(n: int, fs: float, duty: float, mean_burst_s: float, rng: np.random.Generator) -> np.ndarray:
    """0/1 gate of random bursts with the given average duty cycle."""
    gate = np.zeros(n, dtype=np.float32)
    mean_gap = mean_burst_s * (1 - duty) / max(duty, 1e-6)
    pos = int(rng.exponential(mean_gap) * fs * rng.random())
    while pos < n:
        length = int(max(rng.exponential(mean_burst_s), 60e-6) * fs)
        gate[pos:pos + length] = 1.0
        pos += length + int(max(rng.exponential(mean_gap), 30e-6) * fs)
    return gate


@dataclass
class Emitter:
    fc: float                      # Hz
    kind: str = "ntsc"             # "ntsc" | "pal" | "ofdm" | "cw"
    power_db: float = -60.0        # dBFS referred to 0 dB receiver gain
    bw: float = 18e6               # for "ofdm"
    duty: float = 1.0              # for "ofdm": < 1 makes it bursty
    burst_s: float = 1.0e-3
    invert: bool = False


class FakeRadio:
    """A RadioSource that synthesises a scene."""

    def __init__(self, emitters: List[Emitter], seed: int = 1, noise_dbfs_hz: float = NOISE_DBFS_HZ,
                 alias_db: float = -22.0, image_db: float = -38.0, dc_over_noise_db: float = 8.0):
        self.emitters = list(emitters)
        self.limits = RadioLimits()
        self.rng = np.random.default_rng(seed)
        self.noise_dbfs_hz = noise_dbfs_hz
        self.alias_db = alias_db
        self.image_db = image_db
        self.dc_over_noise_db = dc_over_noise_db
        self.t = 0.0
        self.captures = []          # (fc, fs, n, gain) of every request, for assertions

    def _render(self, fc, fs, bw, n, gain):
        rng = self.rng
        sig = np.zeros(n, dtype=np.complex64)
        k = np.arange(n)
        for e in self.emitters:
            df = e.fc - fc
            if abs(df) > 1.4 * fs:
                continue
            amp = FULL_SCALE * 10.0 ** ((e.power_db + gain) / 20.0)
            # outside the passband the analog filter attenuates, but not enough to
            # stop a strong emitter folding back into the capture as an alias
            over = abs(df) - 0.5 * bw
            if over > 0:
                amp *= 10.0 ** (self.alias_db * (1.0 + over / (0.5 * fs)) / 20.0)
            if e.kind in ("ntsc", "pal"):
                x = fm_video(n, fs, t0=self.t, standard=e.kind.upper(), invert=e.invert)
            elif e.kind == "ofdm":
                x = ofdm_like(n, fs, min(e.bw, 0.98 * fs), rng)
                if e.duty < 1.0:
                    x = x * burst_gate(n, fs, e.duty, e.burst_s, rng)
            elif e.kind == "cw":
                x = np.ones(n, dtype=np.complex64)
            else:
                raise ValueError(e.kind)
            sig += (amp * x * np.exp(2j * np.pi * (df / fs) * k)).astype(np.complex64)
        sig = sig + np.conj(sig) * 10.0 ** (self.image_db / 20.0)          # IQ image
        sigma = FULL_SCALE * 10.0 ** ((self.noise_dbfs_hz + 10 * np.log10(fs) + gain) / 20.0) / np.sqrt(2)
        noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * sigma
        dc = sigma * np.sqrt(2.0 / 1024) * 10.0 ** (self.dc_over_noise_db / 20.0) * 4.0   # LO leakage
        return sig + noise.astype(np.complex64) + np.complex64(dc)

    def capture(self, fc, fs, bw, n, gain=None, fresh=True) -> Capture:
        n = int(n)
        if gain is None:
            gain = 40.0
            for _ in range(3):      # crude auto-ranging, like the real source
                peak = np.percentile(np.abs(self._render(fc, fs, bw, 1 << 13, gain).real), 99.9)
                gain = float(np.clip(round(gain + 20 * np.log10(500.0 / max(peak, 1.0))), 0, 62))
        gain = float(int(round(min(max(gain, 0.0), 73.0))))
        x = self._render(fc, fs, bw, n, gain)
        re = np.clip(np.round(x.real), -FULL_SCALE, FULL_SCALE)
        im = np.clip(np.round(x.imag), -FULL_SCALE, FULL_SCALE)
        clipped = bool(max(np.abs(re).max(), np.abs(im).max()) >= 2040)
        self.t += n / fs + 0.05
        self.captures.append((fc, fs, n, gain))
        return Capture(iq=(re + 1j * im).astype(np.complex64), fc=float(fc), fs=float(fs), bw=float(bw),
                       gain=gain, t=self.t, clipped=clipped)

    def close(self) -> None:
        pass


def capture_of(x: np.ndarray, fs: float = 20e6, fc: float = 5800e6, gain: float = 40.0) -> Capture:
    return Capture(iq=np.asarray(x, dtype=np.complex64), fc=fc, fs=fs, bw=0.9 * fs, gain=gain)


# --------------------------------------------------------------------------- #
# sanity checks of the fakes themselves
# --------------------------------------------------------------------------- #
def test_video_baseband_has_sync_duty():
    t = np.arange(400000) / 20e6
    for std in ("NTSC", "PAL"):
        v = video_baseband(t, std)
        duty = np.mean(v < -30)
        assert 0.06 < duty < 0.12, (std, duty)


def test_fm_video_is_constant_envelope_and_zero_mean_frequency():
    x = fm_video(1 << 18, 20e6)
    assert np.allclose(np.abs(x), 1.0, atol=1e-4)
    inst = np.angle(x[1:] * np.conj(x[:-1])) * 20e6 / (2 * np.pi)
    assert abs(inst.mean()) < 0.25e6
    assert -4.0e6 < np.percentile(inst, 1) < -1.5e6


def test_fake_radio_noise_scales_with_gain_and_clips():
    r = FakeRadio([])
    a = r.capture(5500e6, 20e6, 18e6, 1 << 14, gain=40)
    b = r.capture(5500e6, 20e6, 18e6, 1 << 14, gain=60)
    ratio = np.std(b.iq) / np.std(a.iq)
    assert 8.0 < ratio < 12.5
    r2 = FakeRadio([Emitter(5500e6, "cw", power_db=-40.0)])
    assert r2.capture(5500e6, 20e6, 18e6, 1 << 14, gain=60).clipped
    assert not r2.capture(5500e6, 20e6, 18e6, 1 << 14, gain=20).clipped


def test_burst_gate_duty():
    rng = np.random.default_rng(3)
    g = burst_gate(1 << 21, 20e6, 0.3, 1e-3, rng)
    assert 0.15 < g.mean() < 0.45


def load_fixture(name: str) -> Capture:
    """A real capture stored under tests/data/scan_*.npz (int8 IQ plus scale)."""
    import os

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", name + ".npz")
    if not os.path.exists(path):
        import pytest
        pytest.skip(f"tests/data/{name}.npz not present (real captures are site-specific)")
    d = np.load(path)
    raw = d["iq"].astype(np.float32) * float(d["scale"])
    iq = (raw[:, 0] + 1j * raw[:, 1]).astype(np.complex64)
    return Capture(iq=iq, fc=float(d["fc"]), fs=float(d["fs"]), bw=float(d["bw"]), gain=float(d["gain"]))


def noise(n: int, rms: float = 30.0, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * rms / np.sqrt(2)).astype(np.complex64)
