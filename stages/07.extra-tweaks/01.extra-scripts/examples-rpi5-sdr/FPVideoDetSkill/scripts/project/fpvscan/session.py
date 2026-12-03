"""Application logic shared by the GUI and the headless mode.

The Pluto has one receive chain, so scanning and viewing take turns. A Session
owns the radio and does one thing at a time: `scan()` sweeps and classifies,
`view_step()` captures one burst on the selected feed and decodes it.

While viewing, the link is the bottleneck (about 90 ms to move one burst over
USB against about 30 ms to decode it), so the next burst is always requested
before the current one is decoded. That keeps the receiver busy all the time
and brings the picture rate up from about 7 to about 10 per second.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from .channels import SCAN_RANGES
from .types import KIND_ANALOG, Capture, Detection, Frame, RadioSource


def open_radio(uri: Optional[str] = None, sim: bool = False, replay: Optional[str] = None,
               verbose: bool = False, realtime: bool = False) -> Tuple[RadioSource, str]:
    """Create the radio source for the chosen mode; returns (radio, description).

    `realtime` affects the simulation and replay only: captures are paced like
    the real link, so a person watching sees a natural picture rate.
    """
    if sim:
        from .synth import SimRadio, default_scene
        return SimRadio(default_scene(), realtime=realtime), "simulated scene"
    if replay:
        from .radio import ReplaySource
        return ReplaySource(replay, realtime=realtime), f"replay of {replay}"
    from . import DEFAULT_URI
    from .radio import PlutoSource
    radio = PlutoSource(uri or DEFAULT_URI, verbose=verbose)
    desc = f"ADALM-Pluto at {radio.uri}"
    if radio.stream_uri != radio.uri:
        desc += f" (video streamed over {radio.stream_uri})"
    return radio, desc


def parse_ranges(bands: Optional[Sequence[str]] = None,
                 ranges: Optional[Sequence[str]] = None) -> List[Tuple[float, float]]:
    """Scan ranges in Hz from band names ('5.8G') and/or 'LO:HI' strings in MHz."""
    out: List[Tuple[float, float]] = []
    for b in bands or []:
        key = b.strip()
        if key not in SCAN_RANGES:
            raise ValueError(f"unknown band {b!r}; choose from {', '.join(SCAN_RANGES)}")
        out.append(SCAN_RANGES[key])
    for r in ranges or []:
        try:
            lo, hi = r.split(":")
            lo_hz, hi_hz = float(lo) * 1e6, float(hi) * 1e6
        except ValueError:
            raise ValueError(f"bad range {r!r}: expected LO:HI in MHz, for example 5600:5950") from None
        if hi_hz <= lo_hz:
            raise ValueError(f"bad range {r!r}: expected LO:HI in MHz with HI > LO")
        out.append((lo_hz, hi_hz))
    return out or list(SCAN_RANGES.values())


@dataclass
class ViewStats:
    buffers: int = 0
    frames: int = 0
    locked_frames: int = 0
    fps: float = 0.0
    capture_ms: float = 0.0
    decode_ms: float = 0.0
    _times: deque = field(default_factory=lambda: deque(maxlen=20))

    def tick(self, n_frames: int) -> None:
        now = time.perf_counter()
        for _ in range(n_frames):
            self._times.append(now)
        if len(self._times) >= 2 and self._times[-1] > self._times[0]:
            self.fps = (len(self._times) - 1) / (self._times[-1] - self._times[0])


class Session:
    def __init__(self, radio: RadioSource, ranges: Optional[Sequence[Tuple[float, float]]] = None,
                 mode: str = "quality", colour: bool = True):
        self.radio = radio
        self.ranges = list(ranges) if ranges else list(SCAN_RANGES.values())
        self.mode = mode
        self.colour = colour
        self.result = None                    # last ScanResult
        self.scan_seconds = 0.0
        self.selected: Optional[Detection] = None
        self.stats = ViewStats()
        self.last_capture: Optional[Capture] = None
        self._decoder = None
        self._cap = None
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fpvscan-capture")
        self._pending = None                  # Future of the burst being captured ahead

    # -- scanning ------------------------------------------------------------ #
    def scan(self, progress: Optional[Callable] = None, **kwargs):
        """Sweep and classify. Extra keyword arguments go to `fpvscan.scan.scan`
        (for example `on_detection`)."""
        from .scan import scan
        with self._lock:
            self._drain()
            t0 = time.perf_counter()
            self.result = scan(self.radio, ranges=self.ranges, progress=progress, **kwargs)
            self.scan_seconds = time.perf_counter() - t0
            return self.result

    @property
    def detections(self) -> List[Detection]:
        return list(self.result.detections) if self.result is not None else []

    def analog_feeds(self) -> List[Detection]:
        return [d for d in self.detections if d.kind == KIND_ANALOG]

    def strongest_analog(self) -> Optional[Detection]:
        feeds = self.analog_feeds()
        # by received power (referred to a common gain), which unlike SNR does
        # not depend on what else shared the capture
        return max(feeds, key=lambda d: (d.power_db, d.snr_db)) if feeds else None

    # -- viewing ------------------------------------------------------------- #
    def select(self, det: Optional[Detection]) -> None:
        """Choose the feed to view (None stops viewing)."""
        from .demod import VideoDecoder, recommended_capture
        with self._lock:
            self._drain()
            self.selected = det
            self.stats = ViewStats()
            if det is None:
                self._decoder = self._cap = None
                return
            self._decoder = VideoDecoder(standard=det.standard, colour=self.colour)
            self._cap = recommended_capture(det.standard, mode=self.mode)

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self.mode = mode
            if self.selected is not None:
                self.select(self.selected)

    def set_colour(self, colour: bool) -> None:
        with self._lock:
            self.colour = bool(colour)
            if self.selected is not None:
                self.select(self.selected)

    def _grab(self, fc: float, p: dict):
        t0 = time.perf_counter()
        cap = self.radio.capture(fc, p["fs"], p["bw"], p["n"], gain=None, fresh=False)
        return cap, time.perf_counter() - t0

    def _drain(self) -> None:
        """Wait for the capture running ahead (if any) and discard it, so the
        radio is free and no burst from the previous feed is decoded later."""
        fut, self._pending = self._pending, None
        if fut is not None:
            try:
                fut.result()
            except Exception:
                pass

    def view_step(self) -> List[Frame]:
        """Decode one burst of the selected feed; the next burst is captured
        meanwhile. Radio errors are raised here."""
        with self._lock:
            if self.selected is None or self._decoder is None:
                return []
            fut, self._pending = self._pending, None
            if fut is None:
                fut = self._pool.submit(self._grab, self.selected.fc, self._cap)
            cap, capture_s = fut.result()
            self._pending = self._pool.submit(self._grab, self.selected.fc, self._cap)
            t1 = time.perf_counter()
            frames = self._decoder.decode(cap)
            decode_s = time.perf_counter() - t1
            self.last_capture = cap
            st = self.stats
            st.buffers += 1
            st.frames += len(frames)
            st.locked_frames += sum(1 for f in frames if f.locked)
            a = 0.2 if st.buffers > 1 else 1.0
            st.capture_ms += a * (capture_s * 1e3 - st.capture_ms)
            st.decode_ms += a * (decode_s * 1e3 - st.decode_ms)
            st.tick(len(frames))
            return frames

    def close(self) -> None:
        with self._lock:
            self._drain()
            self._pool.shutdown(wait=True)
            try:
                self.radio.close()
            except Exception:
                pass
