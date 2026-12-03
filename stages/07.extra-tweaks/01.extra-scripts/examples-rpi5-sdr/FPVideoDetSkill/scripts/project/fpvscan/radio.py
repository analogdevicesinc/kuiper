"""Radio sources: the ADALM-Pluto (receive only) and recorded captures.

Measured on the Pluto used for development (Rev.C, fw v0.39, USB 2.0):

* Sustained throughput is about 21 MB/s over the `ip:` backend and 32 MB/s over
  `usb:` (5.3 and 8 MSPS of 16-bit IQ), far below the 20 MSPS an analog video
  feed needs. Samples inside one IIO buffer are contiguous at any rate up to
  61.44 MSPS, so everything here works in bursts: one buffer per Capture.
* After a retune the kernel's queued buffers still hold samples taken at the
  old frequency. The only reliable way to get clean data is to destroy the
  buffer and create a new one after the attribute writes, which is what
  `fresh=True` does (about 45 ms over ip, 80 ms over usb).
* The two backends are good at different things, so when the Pluto is reachable
  both ways the control connection and the retune-heavy `fresh=True` captures
  (sweeps) use `ip:`, and continuous viewing (`fresh=False`) streams over `usb:`.
* The AD936x changes its real gain when the LO crosses a gain-table boundary
  (1.3 and 4 GHz), so the gain is rewritten and read back after every retune.

This module never writes a TX attribute and never creates a TX buffer.
"""
from __future__ import annotations

import glob
import json
import os
import threading
import time
from typing import Optional

import numpy as np

from . import DEFAULT_URI
from .types import Capture, RadioLimits

ADC_FULL_SCALE = 2047.0
_CLIP_LEVEL = 2040


def iq_from_int16(raw: np.ndarray) -> np.ndarray:
    """Interleaved int16 I,Q (any shape with an even element count) -> complex64."""
    return np.ascontiguousarray(raw, dtype=np.int16).reshape(-1).astype(np.float32).view(np.complex64)


# --------------------------------------------------------------------------- #
# Pluto
# --------------------------------------------------------------------------- #
class PlutoSource:
    """Burst receiver on an ADALM-Pluto. Receive only."""

    def __init__(self, uri: str = DEFAULT_URI, prefer_usb: bool = True,
                 kernel_buffers: int = 4, verbose: bool = False):
        import iio  # imported here so the rest of the package works without libiio

        self._iio = iio
        self._lock = threading.RLock()
        self._verbose = verbose
        self.uri = uri
        # A bare "ip:" or "usb:" makes libiio pick a device by itself (over the
        # network, by DNS-SD). Only an explicitly addressed device is ever opened.
        backend, _, address = uri.partition(":")
        if backend not in ("ip", "usb") or not address.strip():
            raise ValueError(f"radio URI {uri!r} must name one device explicitly, "
                             f"for example {DEFAULT_URI} or usb:1.2.5")
        self._ctx = iio.Context(uri)
        model = self._ctx.attrs.get("hw_model", "")
        if "PlutoSDR" not in model and "Pluto" not in model:
            self._ctx = None
            raise RuntimeError(f"{uri} is not an ADALM-Pluto (hw_model={model!r}); refusing to use it")
        self._phy = self._ctx.find_device("ad9361-phy")
        self._rxdev = self._ctx.find_device("cf-ad9361-lpc")
        if self._phy is None or self._rxdev is None:
            raise RuntimeError(f"{self.uri}: AD936x devices not found")
        self._rxlo = self._phy.find_channel("altvoltage0", True)
        self._rxch = self._phy.find_channel("voltage0", False)
        self._prepare_rxdev(self._rxdev, kernel_buffers)

        # Streaming device: the same Pluto over USB when available (1.5x the throughput).
        self._stream_ctx = None
        self._stream_rxdev = self._rxdev
        self.stream_uri = uri
        if prefer_usb and uri.startswith("ip:"):
            usb_uri = self._find_usb_twin(self._ctx.attrs.get("hw_serial", ""))
            if usb_uri:
                try:
                    usb_ctx = iio.Context(usb_uri)
                    if usb_ctx.attrs.get("hw_serial", "") != self._ctx.attrs.get("hw_serial", ""):
                        raise RuntimeError("serial number mismatch")
                    usb_dev = usb_ctx.find_device("cf-ad9361-lpc")
                    self._prepare_rxdev(usb_dev, kernel_buffers)
                    self._stream_ctx, self._stream_rxdev, self.stream_uri = usb_ctx, usb_dev, usb_uri
                except Exception as exc:  # no permission, busy, ... stream over ip instead
                    self._log(f"usb backend unavailable ({exc}); streaming over {uri}")

        lo_lim = _parse_range(self._rxlo.attrs["frequency_available"].value, (70e6, 6000e6))
        fs_lim = _parse_range(self._rxch.attrs["sampling_frequency_available"].value, (2.084e6, 61.44e6))
        bw_lim = _parse_range(self._rxch.attrs["rf_bandwidth_available"].value, (200e3, 56e6))
        self.limits = RadioLimits(fc_min=lo_lim[0], fc_max=lo_lim[1], fs_min=max(fs_lim[0], 2.084e6),
                                  fs_max=fs_lim[1], bw_max=bw_lim[1], max_samples=1 << 22)

        # Explicit receive-side state; nothing is inherited from earlier sessions.
        self._write(self._rxlo, "powerdown", "0")
        self._write(self._rxch, "gain_control_mode", "manual")
        self._try_write(self._rxch, "rf_port_select", "A_BALANCED")
        self._try_write(self._rxch, "filter_fir_en", "0")
        for attr in ("bb_dc_offset_tracking_en", "rf_dc_offset_tracking_en", "quadrature_tracking_en"):
            self._try_write(self._rxch, attr, "1")

        self._buf = None
        self._buf_n = 0
        self._buf_dev = None
        self._fc = self._fs = self._bw = None
        self._gain: Optional[float] = None        # gain the hardware reports
        self._gain_req: Optional[float] = None    # last manual gain asked for
        self._auto_gain_fc: Optional[float] = None
        self.fs_actual = 0.0

    # -- public API ---------------------------------------------------------- #
    def capture(self, fc: float, fs: float, bw: float, n: int,
                gain: Optional[float] = None, fresh: bool = True) -> Capture:
        with self._lock:
            n = int(min(max(n, 1024), self.limits.max_samples))
            retuned = self._tune(fc, fs, bw)
            if gain is None:
                # Auto-range when the tuning changed; otherwise keep the gain and
                # only correct it when the last buffer was badly off.
                self._gain_req = None
                if retuned or self._gain is None or self._auto_gain_fc != self._fc:
                    self._autorange()
                    self._auto_gain_fc = self._fc
                    retuned = True
            elif self._gain_req is None or abs(gain - self._gain_req) > 0.01:
                self._set_gain(gain)
                self._gain_req = float(gain)
                self._auto_gain_fc = None
                retuned = True

            raw = np.empty(0, dtype=np.int16)
            for attempt in range(3):
                dev = self._rxdev if fresh else self._stream_rxdev
                try:
                    if (fresh or retuned or attempt > 0 or self._buf is None
                            or self._buf_n != n or self._buf_dev is not dev):
                        self._drop_buffer()
                        self._buf = self._iio.Buffer(dev, n, False)
                        self._buf_n, self._buf_dev = n, dev
                    self._buf.refill()
                    raw = np.frombuffer(self._buf.read(), dtype=np.int16)
                except Exception as exc:
                    # Never keep a buffer that failed: the next call must start clean.
                    self._drop_buffer()
                    if dev is not self._rxdev:
                        # The USB path failed; stream over the control connection instead.
                        self._log(f"usb streaming failed ({exc}); falling back to {self.uri}")
                        self._stream_rxdev, self._stream_ctx, self.stream_uri = self._rxdev, None, self.uri
                        continue
                    raise
                if raw.size >= 2 * n:
                    break
                self._log(f"short buffer ({raw.size // 2} of {n} samples), retrying")
            else:
                self._drop_buffer()
                raise RuntimeError(f"Pluto returned {raw.size // 2} of {n} samples three times in a row")
            peak = int(np.abs(raw).max())
            cap = Capture(iq=iq_from_int16(raw), fc=float(self._fc), fs=float(self.fs_actual),
                          bw=float(self._bw), gain=float(self._gain), t=time.time(),
                          clipped=peak >= _CLIP_LEVEL)
            if gain is None and not fresh:
                self._track_gain(peak)
            return cap

    def close(self) -> None:
        with self._lock:
            self._drop_buffer()
            # Device and channel objects keep their context alive: drop them all
            # so the connections close now rather than at garbage collection.
            self._rxlo = self._rxch = self._phy = None
            self._rxdev = self._stream_rxdev = None
            self._stream_ctx = None
            self._ctx = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def gain(self) -> Optional[float]:
        return self._gain

    # -- internals ----------------------------------------------------------- #
    def _log(self, msg: str) -> None:
        if self._verbose:
            print(f"[pluto] {msg}", flush=True)

    def _find_usb_twin(self, serial: str) -> Optional[str]:
        """USB URI of the same physical Pluto (matched by serial number), if any.

        Only the USB bus is enumerated. pylibiio's all-backend context scan would also scan the
        network, and libiio's network scan opens a context on every IIO device it
        finds there to read its identity, which this application must not do.
        """
        if not serial:
            return None
        iio = self._iio
        try:
            from ctypes import POINTER, byref
            ptr = POINTER(iio._ContextInfoPtr)()
            scan = iio._create_scan_context(b"usb", 0)
            try:
                count = iio._get_context_info_list(scan, byref(ptr))
                try:
                    for i in range(count):
                        uri = iio._context_info_get_uri(ptr[i]).decode("ascii", "replace")
                        desc = iio._context_info_get_description(ptr[i]).decode("ascii", "replace")
                        if uri.startswith("usb:") and serial in desc:
                            return uri
                finally:
                    iio._context_info_list_free(ptr)
            finally:
                iio._destroy_scan_context(scan)
        except Exception as exc:
            self._log(f"usb enumeration failed ({exc})")
        return None

    @staticmethod
    def _prepare_rxdev(dev, kernel_buffers: int) -> None:
        for name in ("voltage0", "voltage1"):
            dev.find_channel(name, False).enabled = True
        try:
            dev.set_kernel_buffers_count(int(kernel_buffers))
        except Exception:
            pass

    @staticmethod
    def _write(chan, attr: str, value: str) -> None:
        chan.attrs[attr].value = value

    @staticmethod
    def _try_write(chan, attr: str, value: str) -> None:
        try:
            if attr in chan.attrs and chan.attrs[attr].value.strip() != value:
                chan.attrs[attr].value = value
        except Exception:
            pass

    def _drop_buffer(self) -> None:
        if self._buf is not None:
            try:
                self._buf.cancel()
            except Exception:
                pass
            self._buf = None
            self._buf_n = 0
            self._buf_dev = None

    def _tune(self, fc: float, fs: float, bw: float) -> bool:
        """Apply tuning; returns True if anything changed."""
        lim = self.limits
        fc = float(min(max(fc, lim.fc_min), lim.fc_max))
        fs = float(min(max(fs, lim.fs_min), lim.fs_max))
        bw = float(min(max(bw, 200e3), lim.bw_max))
        changed = False
        if self._fs is None or abs(fs - self._fs) > 0.5:
            self._drop_buffer()
            self._write(self._rxch, "sampling_frequency", str(int(round(fs))))
            self._fs = fs
            self.fs_actual = float(self._rxch.attrs["sampling_frequency"].value)
            self._bw = None            # a rate change reloads the analog filters
            changed = True
        if self._bw is None or abs(bw - self._bw) > 0.5:
            self._write(self._rxch, "rf_bandwidth", str(int(round(bw))))
            self._bw = bw
            changed = True
        if self._fc is None or abs(fc - self._fc) > 0.5:
            self._write(self._rxlo, "frequency", str(int(round(fc))))
            self._fc = fc
            changed = True
            # A new LO band selects another gain table: restore the wanted gain.
            if self._gain_req is not None:
                self._set_gain(self._gain_req)
            elif self._gain is not None:
                self._set_gain(self._gain)
        return changed

    def _gain_range(self):
        try:
            lo, hi = _parse_range(self._rxch.attrs["hardwaregain_available"].value, (0.0, 62.0))
            return max(lo, 0.0), hi
        except Exception:
            return 0.0, 62.0

    def _set_gain(self, gain: float) -> None:
        lo, hi = self._gain_range()
        gain = float(int(round(min(max(gain, lo), hi))))
        self._write(self._rxch, "hardwaregain", str(int(gain)))
        try:      # what the hardware actually applied ("47.000000 dB")
            self._gain = float(self._rxch.attrs["hardwaregain"].value.split()[0])
        except Exception:
            self._gain = gain

    def _peek_peak(self, n: int = 1 << 14) -> float:
        self._drop_buffer()
        raw = np.empty(0, dtype=np.int16)
        for _ in range(3):
            buf = self._iio.Buffer(self._rxdev, n, False)
            buf.refill()
            raw = np.frombuffer(buf.read(), dtype=np.int16)
            del buf
            if raw.size:
                break
        if raw.size == 0:
            return 1.0
        if int(np.abs(raw).max()) >= _CLIP_LEVEL:
            return ADC_FULL_SCALE
        return float(max(np.percentile(np.abs(raw), 99.9), 1.0))

    def _autorange(self, target: float = 500.0) -> None:
        """Pick the gain that puts the signal peak near -12 dBFS."""
        if self._gain is None:
            self._set_gain(40.0)
        for _ in range(4):
            peak = self._peek_peak()
            if peak >= ADC_FULL_SCALE:
                step = -15.0
            else:
                step = 20.0 * np.log10(target / peak)
            new = self._gain + step
            lo, hi = self._gain_range()
            new = float(int(round(min(max(new, lo), hi))))
            if abs(new - self._gain) < 2.0:
                break
            self._set_gain(new)
        self._log(f"auto gain at {self._fc / 1e6:.1f} MHz -> {self._gain:.0f} dB")

    def _track_gain(self, peak: int) -> None:
        """Slow correction while streaming one frequency (takes effect next buffer)."""
        if peak >= _CLIP_LEVEL:
            self._set_gain(self._gain - 6.0)
            self._drop_buffer()
        elif peak < 80:
            lo, hi = self._gain_range()
            if self._gain < hi:
                self._set_gain(self._gain + 6.0)
                self._drop_buffer()


def _parse_range(text: str, default):
    """Parse an IIO '[min step max]' attribute."""
    try:
        parts = text.strip().strip("[]").split()
        return float(parts[0]), float(parts[-1])
    except Exception:
        return default


# --------------------------------------------------------------------------- #
# Recordings
# --------------------------------------------------------------------------- #
def save_capture(cap: Capture, path: str) -> None:
    """Write `path`.npy (int16, shape [N,2] = I,Q) and `path`.json (metadata)."""
    base = path[:-4] if path.endswith(".npy") else path
    os.makedirs(os.path.dirname(os.path.abspath(base)) or ".", exist_ok=True)
    iq = np.asarray(cap.iq)
    raw = np.empty((len(iq), 2), dtype=np.int16)
    raw[:, 0] = np.clip(np.round(iq.real), -32768, 32767)
    raw[:, 1] = np.clip(np.round(iq.imag), -32768, 32767)
    np.save(base + ".npy", raw)
    with open(base + ".json", "w") as fh:
        json.dump({"fc": cap.fc, "fs": cap.fs, "bw": cap.bw, "gain": cap.gain, "n": len(iq),
                   "t": cap.t, "clipped": bool(cap.clipped),
                   "dtype": "int16, shape [N,2] = I,Q"}, fh)


def load_capture(path: str, max_samples: Optional[int] = None) -> Capture:
    """Read a recording written by `save_capture` (or the bring-up scripts)."""
    base = path[:-4] if path.endswith(".npy") else (path[:-5] if path.endswith(".json") else path)
    with open(base + ".json") as fh:
        meta = json.load(fh)
    raw = np.load(base + ".npy", mmap_mode="r")
    if max_samples is not None:
        raw = raw[:max_samples]
    return Capture(iq=iq_from_int16(np.asarray(raw)), fc=float(meta["fc"]), fs=float(meta["fs"]),
                   bw=float(meta.get("bw", meta["fs"])), gain=float(meta.get("gain", 0.0)),
                   t=float(meta.get("t", 0.0)), clipped=bool(meta.get("clipped", False)))


class ReplaySource:
    """Serves recorded captures as if they were coming off the air.

    A request is answered from the recording whose centre frequency is closest
    to the requested one and whose sample rate matches; successive requests for
    the same frequency walk through that recording (and through further
    recordings of the same frequency), wrapping around. Requests that no
    recording covers return receiver-like noise.
    """

    def __init__(self, paths, noise_rms: float = 6.0, realtime: bool = False, seed: int = 0):
        if isinstance(paths, str):
            paths = sorted(glob.glob(os.path.join(paths, "*.json"))) if os.path.isdir(paths) else [paths]
        self._recs = []
        for p in paths:
            try:
                self._recs.append(load_capture(p))
            except Exception:
                continue
        if not self._recs:
            raise FileNotFoundError("ReplaySource: no usable recordings")
        self.limits = RadioLimits()
        self._noise_rms = noise_rms
        self._realtime = realtime
        self._rng = np.random.default_rng(seed)
        self._pos = {}

    def capture(self, fc: float, fs: float, bw: float, n: int,
                gain: Optional[float] = None, fresh: bool = True) -> Capture:
        n = int(n)
        cands = [r for r in self._recs
                 if abs(r.fs - fs) / fs < 0.01 and abs(r.fc - fc) < 0.5 * fs]
        if self._realtime:      # as long as the burst lasts or takes to cross USB 2.0, whichever is longer
            time.sleep(max(n / fs, 4.0 * n / 32e6))
        if not cands:
            noise = (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n)) * self._noise_rms
            return Capture(iq=noise.astype(np.complex64), fc=fc, fs=fs, bw=bw,
                           gain=gain if gain is not None else 40.0, t=time.time())
        best_d = min(abs(r.fc - fc) for r in cands)
        group = [r for r in cands if abs(abs(r.fc - fc) - best_d) < 1.0]
        key = (round(group[0].fc), round(fs))
        idx, off = self._pos.get(key, (0, 0))
        rec = group[idx % len(group)]
        if off + n > len(rec.iq):
            idx, off = idx + 1, 0
            rec = group[idx % len(group)]
        iq = rec.iq[off:off + n]
        self._pos[key] = (idx, off + n)
        if len(iq) < n:
            # The recording is shorter than the request: repeat it. The joins are
            # discontinuities, which is the best a short recording can offer.
            iq = np.resize(iq, n)
        shift = fc - rec.fc
        if abs(shift) > 1.0:
            iq = self._recentre(iq, shift, rec.fs)
        return Capture(iq=np.ascontiguousarray(iq, dtype=np.complex64), fc=fc, fs=rec.fs, bw=bw,
                       gain=rec.gain, t=time.time(), clipped=rec.clipped)

    def _recentre(self, iq: np.ndarray, shift: float, fs: float) -> np.ndarray:
        """Move the spectrum by -shift Hz. Whatever would wrap around the band
        edge is replaced by noise at the recording's floor: a plain mixer would
        fold it back in as a signal that was never there."""
        n = len(iq)
        k = int(round(shift / fs * n))
        if k == 0:
            return iq
        spec = np.fft.fftshift(np.fft.fft(iq))
        floor = np.sqrt(np.median(np.abs(spec) ** 2) / np.log(2.0))      # rms of a noise bin
        out = (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n)) * (floor / np.sqrt(2.0))
        if k > 0:
            out[:n - k] = spec[k:]
        else:
            out[-k:] = spec[:n + k]
        return np.fft.ifft(np.fft.ifftshift(out)).astype(np.complex64)

    def close(self) -> None:
        pass
