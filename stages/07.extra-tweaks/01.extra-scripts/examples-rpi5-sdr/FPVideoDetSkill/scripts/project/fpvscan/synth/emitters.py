"""Things that transmit in a simulated scene.

Every emitter renders itself at the receiver's sample rate, already shifted to
its offset from the receiver's centre frequency, with unit mean power while it
is on. `SimRadio` scales that to ADC counts from `power_dbm` and the gain.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Optional, Tuple

import numpy as np
from scipy import signal

from .channel import fading, multipath, phasor
from .fm import DEFAULT_AUDIO_LEVEL_HZ, DEFAULT_DEVIATION_HZ, AudioSubcarrier, fm_modulate
from .video import LUT_POS, _LUT_N, CompositeEncoder, get_standard

KIND_ANALOG = "analog_video"
KIND_DIGITAL = "digital_video"
KIND_OTHER = "other"


@dataclass
class Emitter:
    """Base class: `fc` in Hz, `power_dbm` is the received power (nominal dBm)."""
    fc: float
    power_dbm: float = -60.0
    name: str = ""

    kind = KIND_OTHER              # what a perfect classifier would report
    label = "emitter"

    def occupied_bw(self) -> float:
        return 0.0

    def render(self, t: float, n: int, fs: float, f_off: float, rng: np.random.Generator) -> np.ndarray:
        raise NotImplementedError

    def truth(self) -> dict:
        return {"name": self.name or self.label, "label": self.label, "kind": self.kind,
                "fc": self.fc, "bw": self.occupied_bw(), "power_dbm": self.power_dbm,
                "standard": getattr(self, "standard", None) if self.kind == KIND_ANALOG else None}


# --------------------------------------------------------------------------- #
@dataclass
class VideoEmitter(Emitter):
    """Analog FPV video transmitter: composite video, FM."""
    standard: str = "NTSC"
    pattern: object = "animated"            # pattern name, image, or callable(frame) -> image
    deviation_hz: float = DEFAULT_DEVIATION_HZ   # sync tip to peak white
    polarity: int = 1                       # +1: sync tips at the lowest frequency
    audio_hz: Optional[float] = 6.5e6       # audio subcarrier, None to omit
    audio_level_hz: float = DEFAULT_AUDIO_LEVEL_HZ
    preemphasis: Optional[str] = None       # None | "525" | "625"
    colour: bool = True
    chroma_gain: float = 1.0                # burst and chroma level relative to the standard
    clock_ppm: float = 33.0                 # camera line clock error relative to the receiver
    freq_error_hz: float = 0.0              # carrier error
    ac_coupled: bool = True                 # carrier sits at the mean of the modulation
    # One echo. The real indoor link is frequency selective: on the recordings the
    # amplitude at the sync-tip frequency is 0.7 (and at times 0.15) of the
    # amplitude at peak white. The default reproduces the milder case.
    multipath_delay_s: float = 60e-9
    multipath_amp: float = 0.2
    multipath_phase: float = 0.25           # cycles; 0.25 puts the weak side at the sync tips
    multipath_drift_hz: float = 0.0         # echo phase rotation, moves the notch over time
    fading_db: float = 0.0
    fading_hz: float = 3.0
    time_offset: float = 0.0137             # so frames do not start at t=0

    kind = KIND_ANALOG
    label = "Analog FM video"

    def __post_init__(self):
        self.standard = get_standard(self.standard).name
        self._enc: Optional[CompositeEncoder] = None

    @property
    def encoder(self) -> CompositeEncoder:
        if self._enc is None:
            self._enc = CompositeEncoder(self.standard, self.pattern, colour=self.colour,
                                         chroma_gain=self.chroma_gain)
        return self._enc

    @property
    def hz_per_ire(self) -> float:
        return self.deviation_hz / get_standard(self.standard).span_ire

    def occupied_bw(self) -> float:
        top = self.audio_hz if self.audio_hz else get_standard(self.standard).luma_bw
        return 2.0 * (0.5 * self.deviation_hz + top)          # Carson's rule

    def frame_at(self, t: float) -> int:
        return self.encoder.frame_index(t + self.time_offset, self.clock_ppm)

    def reference_picture(self, t: float) -> np.ndarray:
        """Picture on the air at simulated time `t`."""
        return self.encoder.reference_picture(self.frame_at(t))

    def render(self, t, n, fs, f_off, rng):
        enc = self.encoder
        ts = t + self.time_offset
        comp = enc.render(ts, n, fs, ppm=self.clock_ppm)
        centre = enc.mean_level(enc.frame_index(ts, self.clock_ppm)) if self.ac_coupled else 0.0
        audio = AudioSubcarrier(self.audio_hz, self.audio_level_hz) if self.audio_hz else None
        iq = fm_modulate(comp, fs, self.hz_per_ire, centre=centre,
                         carrier_offset=f_off + self.freq_error_hz, polarity=self.polarity,
                         audio=audio, t0=ts, preemphasis=self.preemphasis,
                         phase0=float(rng.random()))
        if self.multipath_amp > 0:
            # the echo phase is tied to the transmitter's own frequency, not to the receiver's LO
            ph = self.multipath_phase + self.multipath_drift_hz * t + f_off * self.multipath_delay_s
            iq = multipath(iq, fs, self.multipath_delay_s, self.multipath_amp, phase=ph)
        if self.fading_db > 0:
            iq = fading(iq, fs, self.fading_db, self.fading_hz, t0=t)
        return iq

    def truth(self) -> dict:
        d = super().truth()
        d.update(standard=self.standard, polarity=self.polarity, deviation_hz=self.deviation_hz)
        return d


# --------------------------------------------------------------------------- #
@lru_cache(maxsize=12)
def _ofdm_pool(n_fft: int, n_used: int, native_fs: float, fs: float, seed: int) -> np.ndarray:
    """A long stretch of OFDM with unit power, resampled to `fs` (cached)."""
    rng = np.random.default_rng(seed)
    cp = n_fft // 4
    want = int(max(1 << 20, 0.03 * fs) * native_fs / fs)          # samples at the native rate
    n_sym = -(-want // (n_fft + cp))
    half = n_used // 2
    carriers = np.r_[np.arange(1, half + 1), np.arange(n_fft - half, n_fft)]
    qam = (rng.integers(0, 4, (n_sym, len(carriers))) * 2 - 3) + 1j * (rng.integers(0, 4, (n_sym, len(carriers))) * 2 - 3)
    spec = np.zeros((n_sym, n_fft), np.complex64)
    spec[:, carriers] = qam
    sym = np.fft.ifft(spec, axis=1)
    x = np.concatenate([sym[:, -cp:], sym], axis=1).reshape(-1)
    ratio = Fraction(fs / native_fs).limit_denominator(2000)
    if ratio != 1:
        x = signal.resample_poly(x, ratio.numerator, ratio.denominator)
    x = x / np.sqrt(np.mean(np.abs(x) ** 2))
    return x.astype(np.complex64)


def _pool_slice(pool: np.ndarray, start: int, n: int) -> np.ndarray:
    start %= len(pool)
    if start + n <= len(pool):
        return pool[start:start + n]
    reps = -(-(start + n) // len(pool))
    return np.tile(pool, reps)[start:start + n]


@dataclass
class WifiEmitter(Emitter):
    """Wi-Fi-like traffic: bursts of 802.11-style OFDM (312.5 kHz carrier spacing)."""
    bandwidth: float = 20e6
    duty_cycle: float = 0.15
    burst_ms: Tuple[float, float] = (0.04, 2.0)     # burst length range (log-uniform)
    level_spread_db: float = 6.0                    # burst-to-burst level variation

    kind = KIND_OTHER
    label = "Wi-Fi (bursty OFDM)"

    def occupied_bw(self) -> float:
        return self.bandwidth * 0.83

    def _pool(self, fs: float) -> np.ndarray:
        n_fft = int(round(64 * self.bandwidth / 20e6))
        return _ofdm_pool(n_fft, int(round(n_fft * 52 / 64)), float(self.bandwidth), float(round(fs)), 11)

    def render(self, t, n, fs, f_off, rng):
        pool = self._pool(fs)
        out = np.zeros(n, np.complex64)
        lo, hi = np.log(self.burst_ms[0] * 1e-3), np.log(self.burst_ms[1] * 1e-3)
        mean_on = (self.burst_ms[1] - self.burst_ms[0]) * 1e-3 / (hi - lo)
        duty = min(max(self.duty_cycle, 1e-3), 0.98)
        mean_off = mean_on * (1.0 - duty) / duty
        # start in a random state so short captures see the right duty cycle on average
        pos = -rng.random() * (mean_on + mean_off) * fs
        any_on = False
        while pos < n:
            on = int(np.exp(rng.uniform(lo, hi)) * fs)
            a, b = max(int(pos), 0), min(int(pos) + on, n)
            if b > a:
                amp = 10 ** (rng.uniform(-self.level_spread_db, 0.0) / 20.0)
                out[a:b] = _pool_slice(pool, int(rng.integers(0, len(pool))), b - a) * np.float32(amp)
                any_on = True
            pos += on + rng.exponential(mean_off) * fs
        if any_on and f_off:
            out *= phasor(n, f_off / fs, float(rng.random()))
        return out


@dataclass
class OfdmLinkEmitter(Emitter):
    """Continuous OFDM downlink: stand-in for a digital HD video link
    (LTE-like 15 kHz carrier spacing, 90 % of the channel occupied)."""
    bandwidth: float = 20e6
    duty_cycle: float = 1.0          # < 1 adds a TDD gap every frame
    frame_ms: float = 5.0

    kind = KIND_DIGITAL
    label = "Digital video link (continuous OFDM)"

    def occupied_bw(self) -> float:
        return self.bandwidth * 0.9

    def render(self, t, n, fs, f_off, rng):
        n_fft = int(2 ** np.ceil(np.log2(self.bandwidth / 15e3)))
        native = n_fft * 15e3
        n_used = int(self.bandwidth * 0.9 / 15e3) // 2 * 2
        pool = _ofdm_pool(n_fft, n_used, native, float(round(fs)), 23)
        out = _pool_slice(pool, int(round(t * fs)), n).copy()
        if self.duty_cycle < 1.0:
            frame = self.frame_ms * 1e-3
            ph = ((t + np.arange(n) / fs) / frame) % 1.0
            out[ph > self.duty_cycle] = 0
        if f_off:
            out *= phasor(n, f_off / fs, float(rng.random()))
        return out


@dataclass
class CarrierEmitter(Emitter):
    """Unmodulated carrier."""
    kind = KIND_OTHER
    label = "Unmodulated carrier"

    def occupied_bw(self) -> float:
        return 1e3

    def render(self, t, n, fs, f_off, rng):
        return phasor(n, f_off / fs, float(rng.random()))


@dataclass
class BluetoothEmitter(Emitter):
    """Bluetooth-like hopper: 1 MHz GFSK bursts, a new channel every 625 us.

    `fc` is the centre of the hop set (2441 MHz for the real thing)."""
    n_channels: int = 79
    channel_spacing: float = 1e6
    activity: float = 0.5            # fraction of slots that carry a packet
    burst_s: float = 366e-6
    seed: int = 5

    kind = KIND_OTHER
    label = "Bluetooth-like hopper"

    def occupied_bw(self) -> float:
        return self.n_channels * self.channel_spacing

    def render(self, t, n, fs, f_off, rng):
        out = np.zeros(n, np.complex64)
        slot = 625e-6
        first = int(np.floor(t / slot))
        last = int(np.floor((t + n / fs) / slot))
        for s in range(first, last + 1):
            h = np.random.default_rng((self.seed, s + (1 << 40)))   # hop pattern is a function of time
            if h.random() > self.activity:
                continue
            ch = int(h.integers(0, self.n_channels))
            f = f_off + (ch - (self.n_channels - 1) / 2.0) * self.channel_spacing
            if abs(f) > 0.62 * fs:
                continue
            a = int(round((s * slot - t) * fs))
            m = int(self.burst_s * fs)
            a0, b0 = max(a, 0), min(a + m, n)
            if b0 <= a0:
                continue
            bits = h.integers(0, 2, int(self.burst_s * 1e6) + 2) * 2.0 - 1.0
            k = np.arange(a0 - a, b0 - a)
            nrz = bits[(k * (1e6 / fs)).astype(np.int64)]
            sps = fs / 1e6
            g = signal.windows.gaussian(int(2 * sps) | 1, 0.5 * sps * 0.53)   # BT ~ 0.5
            g /= g.sum()
            fdev = np.convolve(nrz, g, mode="same") * 160e3 + f
            ph = np.cumsum(fdev) / fs + h.random()
            out[a0:b0] = LUT_POS[(ph * _LUT_N).astype(np.int64) & (_LUT_N - 1)]
        return out
