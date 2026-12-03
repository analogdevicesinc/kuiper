"""Synthetic signals and a simulated radio.

Two uses: ground truth for tests (a known picture goes in, so a decoder can be
scored; known non-video signals go in, so a classifier can be scored), and a
hardware-free stand-in for the Pluto (`SimRadio`) so the whole application can
run with nothing on the air.

This package is an independent implementation written from the video
standards. It must not import the decoder or the scanner.

Quick tour:

    from fpvscan.synth import make_video_capture, reference_picture, SimRadio

    cap = make_video_capture("PAL", "geometry", fs=20e6, duration=0.05, snr_db=30)
    truth = reference_picture("geometry", "PAL")          # what a decoder should show

    radio = SimRadio()                                    # default scene
    cap = radio.capture(5732e6, 20e6, 18e6, 3 << 18)      # like PlutoSource.capture
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from ..types import Capture
from .channel import awgn, clock_offset, fading, frequency_shift, multipath, phasor
from .emitters import (BluetoothEmitter, CarrierEmitter, Emitter, OfdmLinkEmitter, VideoEmitter,
                       WifiEmitter)
from .fm import (DEFAULT_AUDIO_LEVEL_HZ, DEFAULT_DEVIATION_HZ, AudioSubcarrier, deemphasis_ba,
                 fm_modulate, preemphasis_ba)
from .measure import measure_video, occupied_bandwidth, sync_pulses
from .oracle import fm_demodulate, oracle_decode
from .patterns import ACTIVE_SIZE, PATTERNS, fit_image, pattern_image
from .simradio import FrontEnd, SimRadio, default_scene, gain_range, video_scene
from .video import (NTSC, PAL, STANDARDS, CompositeEncoder, VideoStandard, active_geometry,
                    burst_lines, encode_composite, get_standard, half_line_pulses,
                    reference_picture)

__all__ = [
    "NTSC", "PAL", "STANDARDS", "VideoStandard", "get_standard", "active_geometry",
    "half_line_pulses", "burst_lines",
    "PATTERNS", "ACTIVE_SIZE", "pattern_image", "fit_image", "reference_picture",
    "CompositeEncoder", "encode_composite",
    "fm_modulate", "AudioSubcarrier", "preemphasis_ba", "deemphasis_ba",
    "DEFAULT_DEVIATION_HZ", "DEFAULT_AUDIO_LEVEL_HZ",
    "awgn", "frequency_shift", "clock_offset", "fading", "multipath", "phasor",
    "Emitter", "VideoEmitter", "WifiEmitter", "OfdmLinkEmitter", "CarrierEmitter", "BluetoothEmitter",
    "SimRadio", "FrontEnd", "default_scene", "video_scene", "gain_range",
    "make_video_capture", "make_noise_capture", "make_emitter_capture", "frames_in_capture",
    "oracle_decode", "fm_demodulate", "measure_video", "occupied_bandwidth", "sync_pulses",
]


def _finish(iq: np.ndarray, amplitude: float, snr_db: Optional[float], quantise: bool,
            rng: np.random.Generator) -> np.ndarray:
    iq = np.asarray(iq, dtype=np.complex64) * np.float32(amplitude)
    if snr_db is not None:
        iq = awgn(iq, snr_db, rng, signal_power=amplitude ** 2)
    if quantise:
        v = iq.view(np.float32)
        np.rint(v, out=v)
        np.clip(v, -2048, 2047, out=v)
    return iq


def make_video_capture(standard: str = "NTSC", pattern="geometry", fs: float = 20e6,
                       duration: float = 0.05, n: Optional[int] = None,
                       snr_db: Optional[float] = None, amplitude: float = 500.0,
                       t0: float = 0.0, clock_ppm: float = 0.0, carrier_offset_hz: float = 0.0,
                       polarity: int = 1, deviation_hz: float = DEFAULT_DEVIATION_HZ,
                       audio_hz: Optional[float] = 6.5e6,
                       audio_level_hz: float = DEFAULT_AUDIO_LEVEL_HZ,
                       preemphasis: Optional[str] = None, colour: bool = True,
                       ac_coupled: bool = True, multipath_amp: float = 0.0,
                       fading_db: float = 0.0, quantise: bool = False,
                       fc: float = 5732e6, seed: int = 0) -> Capture:
    """A clean, fully specified analog video capture for tests.

    The signal is exactly centred on `fc` plus `carrier_offset_hz`; there is no
    receiver model here (use `SimRadio` for that). Sample k was taken at source
    time t0 + k/fs, with time zero at the leading sync edge of line 1 of frame
    0, so the picture on the air is `reference_picture(pattern, standard, f)`
    for the frames listed by `frames_in_capture`. `snr_db` is carrier power
    over noise power in the full sample-rate bandwidth; None means no noise.
    """
    rng = np.random.default_rng(seed)
    if n is None:
        n = int(round(duration * fs))
    em = VideoEmitter(fc=fc, standard=standard, pattern=pattern, deviation_hz=deviation_hz,
                      polarity=polarity, audio_hz=audio_hz, audio_level_hz=audio_level_hz,
                      preemphasis=preemphasis, colour=colour, clock_ppm=clock_ppm,
                      freq_error_hz=carrier_offset_hz, ac_coupled=ac_coupled,
                      multipath_amp=multipath_amp, fading_db=fading_db, time_offset=0.0)
    iq = em.render(t0, int(n), fs, 0.0, rng)
    iq = _finish(iq, amplitude, snr_db, quantise, rng)
    return Capture(iq=iq, fc=fc, fs=float(fs), bw=0.9 * fs, gain=0.0, t=0.0, clipped=False)


def frames_in_capture(standard: str, n: int, fs: float, t0: float = 0.0,
                      clock_ppm: float = 0.0) -> List[Tuple[int, int, int]]:
    """Frames covered by a capture: (frame index, first sample, one past the last sample).
    The first and last entries are usually partial frames."""
    s = get_standard(standard)
    rate = 1.0 + clock_ppm * 1e-6
    tf = s.frame_period
    out = []
    f = int(np.floor(t0 * rate / tf))
    while True:
        a = int(np.ceil((f * tf / rate - t0) * fs))
        b = int(np.ceil(((f + 1) * tf / rate - t0) * fs))
        if a >= n:
            break
        out.append((f, max(a, 0), min(b, n)))
        f += 1
    return out


def make_noise_capture(fs: float = 20e6, duration: float = 0.02, n: Optional[int] = None,
                       rms: float = 27.0, fc: float = 5500e6, seed: int = 0) -> Capture:
    """White Gaussian noise with the given complex rms, like an empty channel."""
    rng = np.random.default_rng(seed)
    if n is None:
        n = int(round(duration * fs))
    iq = rng.standard_normal(2 * n, dtype=np.float32).view(np.complex64) * np.float32(rms / np.sqrt(2.0))
    return Capture(iq=iq, fc=fc, fs=float(fs), bw=0.9 * fs, gain=0.0)


def make_emitter_capture(emitter: Emitter, fs: float = 20e6, duration: float = 0.02,
                         n: Optional[int] = None, snr_db: Optional[float] = 30.0,
                         amplitude: float = 300.0, f_off: float = 0.0, t0: float = 0.0,
                         quantise: bool = False, seed: int = 0) -> Capture:
    """Render any emitter on its own (Wi-Fi, OFDM link, carrier, Bluetooth, video)
    with white noise at `snr_db` below its on-power, without the receiver model."""
    rng = np.random.default_rng(seed)
    if n is None:
        n = int(round(duration * fs))
    iq = emitter.render(t0, int(n), fs, f_off, rng)
    iq = _finish(iq, amplitude, snr_db, quantise, rng)
    return Capture(iq=iq, fc=emitter.fc - f_off, fs=float(fs), bw=0.9 * fs, gain=0.0)
