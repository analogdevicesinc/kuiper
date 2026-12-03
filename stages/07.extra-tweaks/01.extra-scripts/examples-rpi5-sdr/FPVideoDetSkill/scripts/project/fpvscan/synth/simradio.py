"""A simulated receiver that behaves like `fpvscan.radio.PlutoSource`.

The front-end model is fitted to recordings from the Pluto used for
development (2026-12-01), all taken with bw = 0.9 fs:

* Scale: an FM carrier received at -56 dBm (nominal) reads 500 ADC counts at
  47 dB gain, which is what the real test transmitter does.
* Thermal noise: 27 counts rms at 62 dB gain in 20 MSPS / 18 MHz, scaling with
  gain. Its spectrum rolls off towards the band edge (-1 dB at 0.25 fs, -3 dB
  at 0.37 fs, -8 dB at 0.5 fs); the same response is applied to the signals.
* ADC noise: independent of gain. Flat floor plus a steep rise over the outer
  40 % of the band: 6.3 counts rms in total at 20 MSPS, 7.5 at 30.72 MSPS,
  about 13.5 at 61.44 MSPS. Below roughly 50 dB of gain it sets the noise
  floor, so a scan hop has a U-shaped floor, as the real one does.
* DC: the tracking loops leave only a few tenths of a count.

Not measured, only modelled: how much of an emitter just outside the Nyquist
band folds back in (`FrontEnd.alias_stop*`), and the response for bw other
than 0.9 fs.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import List, Optional, Sequence

import numpy as np
import scipy.fft as sfft

from ..types import Capture, RadioLimits
from .emitters import (BluetoothEmitter, CarrierEmitter, Emitter, OfdmLinkEmitter, VideoEmitter,
                       WifiEmitter)

ADC_FULL_SCALE = 2047.0
_CLIP_LEVEL = 2040

# Channel response in dB against x = |f| / (fs/2), from the thermal noise
# spectrum at 62 dB gain (20 and 61.44 MSPS agree to within 1 dB).
_RESP_X = np.array([0.0, 0.1, 0.3, 0.45, 0.55, 0.65, 0.75, 0.85, 0.93, 0.98, 1.0])
_RESP_DB = np.array([0.0, -0.05, -0.45, -0.85, -1.25, -1.95, -3.15, -5.2, -7.0, -7.7, -8.0])
# ADC noise, as variance per sample if it were white (counts^2): a floor that
# depends on the sample rate plus a rise towards the band edge.
_ADC_X = np.array([0.0, 0.45, 0.55, 0.65, 0.75, 0.85, 0.93, 0.98, 1.0])
_ADC_EDGE = np.array([0.0, 0.2, 3.0, 16.0, 50.0, 115.0, 162.0, 176.0, 178.0])
_ADC_FS = np.array([20e6, 30.72e6, 61.44e6])
_ADC_FLOOR = np.array([3.3, 21.0, 150.0])
_ADC_EDGE_SCALE = np.array([1.0, 1.0, 0.87])


@dataclass
class FrontEnd:
    """Receiver model parameters."""
    k_dbfs: float = -3.4               # dBFS = power_dbm + gain_db + k_dbfs
    n0_dbm_hz: float = -168.0          # thermal noise density at band centre, referred to the input
    adc_noise_scale: float = 1.0       # 0 switches the ADC noise off
    dc_counts: float = 0.2             # residual LO leakage after DC tracking
    alias_stop_db: float = 60.0        # attenuation reached ...
    alias_stop: float = 0.65           # ... at this fraction of fs (it is 8 dB at fs/2)
    quantise: bool = True              # round to whole ADC counts

    def amplitude(self, power_dbm: float, gain_db: float) -> float:
        """ADC counts (rms amplitude) for a given received power and gain."""
        return ADC_FULL_SCALE * 10 ** ((power_dbm + gain_db + self.k_dbfs) / 20.0)

    def response_sq(self, f, fs: float, bw: float) -> np.ndarray:
        """Power gain for a component whose true baseband frequency is `f`.

        Inside the Nyquist band this is the measured channel response. Beyond
        fs/2 it keeps falling; whatever is left folds back as an alias, which
        is how a strong neighbour shows up in the wrong place.
        """
        f = np.abs(np.asarray(f, dtype=np.float64))
        x = f / (0.5 * fs)
        db = np.interp(x, _RESP_X, _RESP_DB)
        slope = (self.alias_stop_db + _RESP_DB[-1]) / (2.0 * self.alias_stop - 1.0)
        db = np.where(x > 1.0, np.maximum(_RESP_DB[-1] - slope * (x - 1.0), -160.0), db)
        g = 10 ** (db / 10.0)
        if abs(bw - 0.9 * fs) > 1.0:       # analog filter narrower or wider than in the recordings
            def bbf(width):
                return 1.0 / (1.0 + (f / (0.7 * width)) ** 6)
            g = g * bbf(bw) / bbf(0.9 * fs)
        return g

    def total_gain(self, f, fs: float, bw: float):
        """Amplitude gain at true baseband frequency `f` (see `response_sq`)."""
        return np.sqrt(self.response_sq(f, fs, bw))

    def adc_noise_density(self, f, fs: float) -> np.ndarray:
        """ADC noise spectrum: variance per sample it would have if white at this level."""
        x = np.minimum(np.abs(np.asarray(f, dtype=np.float64)) / (0.5 * fs), 1.0)
        floor = np.interp(fs, _ADC_FS, _ADC_FLOOR)
        scale = np.interp(fs, _ADC_FS, _ADC_EDGE_SCALE)
        return self.adc_noise_scale * (floor + scale * np.interp(x, _ADC_X, _ADC_EDGE))


def gain_range(fc: float):
    """AD9361 manual gain limits (dB) for a receive frequency, clamped at 0 like PlutoSource."""
    if fc <= 1.3e9:
        return 0.0, 73.0
    if fc <= 4.0e9:
        return 0.0, 71.0
    return 0.0, 62.0


class SimRadio:
    """RadioSource that renders a scene of emitters instead of talking to hardware.

    scene            list of emitters (default: `default_scene()`)
    seed             makes noise, bursts and phases repeatable
    realtime         sleep so that a call takes as long as the real radio would
                     (retune about 45 ms, transfer at `throughput_mbps`). Simulated
                     time advances by those amounts either way, so use this for
                     anything a person watches: without it the pictures play fast.
    throughput_mbps  USB throughput to imitate, MB/s (32 = usb backend, 21 = ip)
    """

    def __init__(self, scene: Optional[Sequence[Emitter]] = None, seed: int = 0,
                 realtime: bool = False, throughput_mbps: float = 32.0, retune_s: float = 0.045,
                 frontend: Optional[FrontEnd] = None, start_time: float = 0.0):
        self.scene: List[Emitter] = list(default_scene() if scene is None else scene)
        self.frontend = frontend or FrontEnd()
        self.limits = RadioLimits()
        self.uri = "sim:"
        self.realtime = bool(realtime)
        self.throughput = float(throughput_mbps) * 1e6
        self.retune_s = float(retune_s)
        self._rng = np.random.default_rng(seed)
        self._t = float(start_time)          # simulated time at which the next capture may start
        self._fc = self._fs = self._bw = None
        self._gain: Optional[float] = None
        self._auto_gain_fc: Optional[float] = None
        self._n_last = 0
        self._shape_cache = {}
        self._lock = threading.RLock()
        self._pool = None
        self._gens = None
        self.fs_actual = 0.0
        self.last_capture_time = 0.0         # simulated start time of the last capture

    # -- RadioSource --------------------------------------------------------- #
    def capture(self, fc: float, fs: float, bw: float, n: int,
                gain: Optional[float] = None, fresh: bool = True) -> Capture:
        with self._lock:
            return self._capture(fc, fs, bw, n, gain, fresh)

    def _capture(self, fc, fs, bw, n, gain, fresh) -> Capture:
        wall0 = time.perf_counter()
        t_begin = self._t
        n = int(min(max(n, 1024), self.limits.max_samples))
        retuned = self._tune(fc, fs, bw)
        if gain is None:
            if retuned or self._gain is None or self._auto_gain_fc != self._fc:
                self._autorange()
                self._auto_gain_fc = self._fc
                retuned = True
        elif self._gain is None or abs(gain - self._gain) > 0.01:
            self._set_gain(gain)
            retuned = True
        if fresh or retuned or self._n_last != n:
            self._t += self.retune_s             # new buffer: nothing queued
        self._n_last = n

        iq = self._render(self._t, n)
        peak = float(np.abs(iq.view(np.float32)).max()) if n else 0.0
        clipped = peak >= _CLIP_LEVEL
        self.last_capture_time = self._t
        # the next buffer cannot start before this one has been shipped to the host
        self._t += max(n / self._fs, 4.0 * n / self.throughput)
        if gain is None and not fresh:
            self._track_gain(peak)
        cap = Capture(iq=iq, fc=float(self._fc), fs=float(self._fs), bw=float(self._bw),
                      gain=float(self._gain), t=time.time(), clipped=bool(clipped))
        if self.realtime:
            spare = (self._t - t_begin) - (time.perf_counter() - wall0)
            if spare > 0:
                time.sleep(spare)
        return cap

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- extras -------------------------------------------------------------- #
    @property
    def gain(self) -> Optional[float]:
        return self._gain

    @property
    def time(self) -> float:
        """Simulated seconds since the radio was created."""
        return self._t

    def truth(self) -> List[dict]:
        """What is really on the air: one dict per emitter (name, kind, fc, bw, standard, ...)."""
        return [e.truth() for e in self.scene]

    # -- internals ----------------------------------------------------------- #
    def _tune(self, fc: float, fs: float, bw: float) -> bool:
        lim = self.limits
        fc = float(min(max(fc, lim.fc_min), lim.fc_max))
        fs = float(min(max(fs, lim.fs_min), lim.fs_max))
        bw = float(min(max(bw, 200e3), lim.bw_max))
        changed = (self._fc is None or abs(fc - self._fc) > 0.5 or abs(fs - self._fs) > 0.5
                   or abs(bw - self._bw) > 0.5)
        self._fc, self._fs, self._bw = fc, fs, bw
        self.fs_actual = fs
        return changed

    def _set_gain(self, gain: float) -> None:
        lo, hi = gain_range(self._fc)
        self._gain = float(int(round(min(max(gain, lo), hi))))

    def _autorange(self, target: float = 500.0) -> None:
        if self._gain is None:
            self._set_gain(40.0)
        for _ in range(4):
            self._t += 0.004
            x = self._render(self._t, 1 << 14).view(np.float32)
            a = np.abs(x)
            if a.max() >= _CLIP_LEVEL:
                step = -15.0
            else:
                step = 20.0 * np.log10(target / max(float(np.percentile(a, 99.9)), 1.0))
            lo, hi = gain_range(self._fc)
            new = float(int(round(min(max(self._gain + step, lo), hi))))
            if abs(new - self._gain) < 2.0:
                break
            self._gain = new

    def _track_gain(self, peak: float) -> None:
        if peak >= _CLIP_LEVEL:
            self._set_gain(self._gain - 6.0)
            self._n_last = 0
        elif peak < 80:
            lo, hi = gain_range(self._fc)
            if self._gain < hi:
                self._set_gain(self._gain + 6.0)
                self._n_last = 0

    def _shapes(self, n: int):
        """Frequency responses on the FFT grid, cached per tuning:
        (signal amplitude response, thermal noise shape with unit mean,
        ADC noise density, mean of the power response)."""
        key = (n, round(self._fs), round(self._bw))
        hit = self._shape_cache.get(key)
        if hit is None:
            fe = self.frontend
            f = np.fft.fftfreq(n, 1.0 / self._fs)
            h2 = fe.response_sq(f, self._fs, self._bw)
            ad = fe.adc_noise_density(f, self._fs)
            hit = (np.sqrt(h2).astype(np.float32), (h2 / h2.mean()).astype(np.float32),
                   ad.astype(np.float32), float(h2.mean()), float(ad.mean()))
            if len(self._shape_cache) > 8:
                self._shape_cache.clear()
            self._shape_cache[key] = hit
        return hit

    def _normal(self, m: int) -> np.ndarray:
        """`m` standard normal float32 values; large requests are filled by four
        generators in parallel (still repeatable for a given seed)."""
        if m < (1 << 18):
            return self._rng.standard_normal(m, dtype=np.float32)
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=4)
            self._gens = [np.random.default_rng(s) for s in
                          np.random.SeedSequence(int(self._rng.integers(0, 2 ** 62))).spawn(4)]
        out = np.empty(m, np.float32)
        edges = np.linspace(0, m, 5).astype(int)
        jobs = [self._pool.submit(g.standard_normal, None, np.float32, out[a:b])
                for g, a, b in zip(self._gens, edges[:-1], edges[1:])]
        for j in jobs:
            j.result()
        return out

    def _noise_mag(self, n, gain, var_t, th, ad) -> np.ndarray:
        key = ("noise", n, round(self._fs), round(self._bw), gain)
        hit = self._shape_cache.get(key)
        if hit is None:
            hit = np.sqrt((0.5 * n) * (var_t * th + ad)).astype(np.float32)
            if len(self._shape_cache) > 8:
                self._shape_cache.clear()
            self._shape_cache[key] = hit
        return hit

    def _fold_weight(self, n: int, df: float) -> np.ndarray:
        """Per-bin amplitude weight for an emitter centred `df` from the LO."""
        key = ("fold", n, round(self._fs), round(self._bw), round(df))
        hit = self._shape_cache.get(key)
        if hit is None:
            f = np.fft.fftfreq(n, 1.0 / self._fs)
            f_true = f + np.round((df - f) / self._fs) * self._fs
            hit = self.frontend.total_gain(f_true, self._fs, self._bw).astype(np.float32)
            if len(self._shape_cache) > 8:
                self._shape_cache.clear()
            self._shape_cache[key] = hit
        return hit

    def noise_rms(self, gain: Optional[float] = None) -> float:
        """Expected complex rms of the noise alone at the current tuning."""
        var_t, var_a = self._noise_vars(self._gain if gain is None else gain, max(self._n_last, 4096))
        return float(np.sqrt(var_t + var_a))

    def _noise_vars(self, gain: float, n: int):
        """(thermal, ADC) noise variance per sample at the current tuning."""
        fe = self.frontend
        _, _, _, h2_mean, ad_mean = self._shapes(n)
        dens = ADC_FULL_SCALE ** 2 * 10 ** ((fe.n0_dbm_hz + gain + fe.k_dbfs) / 10.0)   # counts^2 per Hz
        return dens * self._fs * h2_mean, ad_mean

    def _render(self, t: float, n: int) -> np.ndarray:
        fe = self.frontend
        fc, fs, bw, gain = self._fc, self._fs, self._bw, self._gain
        hmag, th, ad, _, _ = self._shapes(n)
        var_t, var_a = self._noise_vars(gain, n)
        floor = np.sqrt(var_t + var_a)

        # noise, generated in the frequency domain with the measured spectral shape
        spec = self._normal(2 * n).view(np.complex64)
        spec *= self._noise_mag(n, gain, var_t, th, ad)

        inband = None
        for e in self.scene:
            df = e.fc - fc
            half = 0.5 * e.occupied_bw()
            if abs(df) - half > fe.alias_stop * fs:
                continue
            amp = fe.amplitude(e.power_dbm, gain)
            if amp * fe.total_gain(max(abs(df) - half, 0.0), fs, bw) < 0.02 * floor:
                continue
            x = e.render(t, n, fs, df, self._rng)
            if abs(df) + half <= 0.5 * fs:
                # wholly inside the Nyquist band: one shared pass through the channel filter
                inband = x * np.float32(amp) if inband is None else inband + x * np.float32(amp)
            else:
                # Straddles or lies beyond the band edge. Rendering at the capture
                # rate has already folded it; weight every bin by the response at
                # the frequency it really came from.
                s = sfft.fft(x, workers=4)
                s *= self._fold_weight(n, df) * np.float32(amp)
                spec += s
        if inband is not None:
            s = sfft.fft(inband, workers=4)
            s *= hmag
            spec += s
        out = sfft.ifft(spec, workers=4)
        if fe.dc_counts:
            out += np.complex64(fe.dc_counts * (0.6 + 0.8j))
        v = out.view(np.float32)
        if fe.quantise:
            np.rint(v, out=v)
        np.clip(v, -ADC_FULL_SCALE - 1, ADC_FULL_SCALE, out=v)
        return out


# --------------------------------------------------------------------------- #
def default_scene() -> List[Emitter]:
    """What `--sim` shows: two analog feeds, a digital link stand-in, Wi-Fi and Bluetooth."""
    return [
        VideoEmitter(fc=5732e6, power_dbm=-56.0, name="NTSC feed on R3", standard="NTSC",
                     pattern="animated", audio_hz=6.5e6),
        VideoEmitter(fc=5865e6, power_dbm=-64.0, name="PAL feed on A1", standard="PAL",
                     pattern="animated", audio_hz=6.0e6, clock_ppm=-21.0, time_offset=0.0291),
        OfdmLinkEmitter(fc=5800e6, power_dbm=-62.0, name="Digital video link", bandwidth=20e6),
        WifiEmitter(fc=5500e6, power_dbm=-58.0, name="Wi-Fi channel 100", bandwidth=20e6, duty_cycle=0.2),
        CarrierEmitter(fc=5600e6, power_dbm=-78.0, name="Unmodulated carrier"),
        WifiEmitter(fc=2437e6, power_dbm=-60.0, name="Wi-Fi channel 6", bandwidth=20e6, duty_cycle=0.25),
        BluetoothEmitter(fc=2441e6, power_dbm=-66.0, name="Bluetooth"),
    ]


def video_scene(standard: str = "NTSC", pattern="animated", fc: float = 5732e6,
                power_dbm: float = -56.0, **emitter_kwargs) -> List[Emitter]:
    """A scene with a single analog video transmitter."""
    return [VideoEmitter(fc=fc, power_dbm=power_dbm, standard=standard, pattern=pattern,
                         name=f"{standard} feed", **emitter_kwargs)]
