"""FM modulation of a video baseband, as an analog FPV transmitter does it.

Defaults follow the test transmitter measured on 2026-12-01 (NTSC on
5732 MHz): sync tips at the lowest frequency, about 39 kHz per IRE (1.54 to
1.64 MHz of sync depth depending on how it is measured, so 5.5 MHz from sync
tip to peak white), carrier at the average of the modulation (the modulator is
AC coupled), and a 6.5 MHz audio subcarrier deviating the carrier by about
0.33 MHz peak.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy import signal

from .video import LUT_POS, _LUT_N

DEFAULT_DEVIATION_HZ = 5.5e6          # sync tip to peak white
DEFAULT_AUDIO_LEVEL_HZ = 0.33e6       # peak deviation of the carrier by the audio subcarrier


@dataclass(frozen=True)
class AudioSubcarrier:
    """FM audio subcarrier added to the video baseband before the modulator."""
    freq: float = 6.5e6               # subcarrier frequency, Hz (6.0 and 6.5 MHz are the common ones)
    level_hz: float = DEFAULT_AUDIO_LEVEL_HZ
    tone_hz: float = 0.0              # audio test tone; 0 = silent (unmodulated subcarrier)
    tone_dev_hz: float = 25e3         # subcarrier deviation by the tone


# CCIR Rec. 405-1 video pre-emphasis, as (zero, pole) corner frequencies and
# low-frequency gain. 625-line: -11 dB at LF, +3 dB at HF, 0 dB at 1.512 MHz,
# which is 10*log10((1 + 10.21 f^2)/(1 + 0.4083 f^2)) - 11 with f in MHz.
# 525-line: -10 dB at LF, +3 dB at HF, 0 dB at 0.7616 MHz; the corner
# frequencies below are derived from those three numbers (not checked against
# the text of the Recommendation).
_PREEMPHASIS = {
    "625": (1.0e6 / np.sqrt(10.21), 1.0e6 / np.sqrt(0.4083), 10 ** (-11.0 / 20)),
    "525": (1.0e6 / np.sqrt(31.1), 1.0e6 / np.sqrt(1.559), 10 ** (-10.0 / 20)),
}


def preemphasis_ba(fs: float, system: str = "625"):
    """Digital (b, a) of the CCIR-405 pre-emphasis network at sample rate `fs`."""
    fz, fp, g = _PREEMPHASIS[str(system)]
    wz, wp = 2 * np.pi * fz, 2 * np.pi * fp
    # H(s) = g (1 + s/wz) / (1 + s/wp)
    b, a = signal.bilinear([g / wz, g], [1.0 / wp, 1.0], fs=fs)
    return b, a


def deemphasis_ba(fs: float, system: str = "625"):
    """Inverse of `preemphasis_ba` (what a receiver applies)."""
    b, a = preemphasis_ba(fs, system)
    return a / b[0], b / b[0]


def fm_modulate(baseband: np.ndarray, fs: float, hz_per_unit: float, centre: float = 0.0,
                carrier_offset: float = 0.0, polarity: int = 1,
                audio: Optional[AudioSubcarrier] = None, t0: float = 0.0,
                preemphasis: Optional[str] = None, phase0: float = 0.0) -> np.ndarray:
    """Frequency-modulate `baseband` onto a unit-amplitude complex carrier.

    Instantaneous frequency = carrier_offset + polarity * hz_per_unit * (baseband - centre)
    (+ the audio subcarrier). polarity=+1 puts the most negative baseband value
    (the sync tip) at the lowest frequency. Returns complex64.
    """
    f = np.asarray(baseband, dtype=np.float32) - np.float32(centre)
    if preemphasis:
        b, a = preemphasis_ba(fs, preemphasis)
        f = signal.lfilter(b, a, f).astype(np.float32)
    f *= np.float32(polarity * hz_per_unit)
    n = len(f)
    if audio is not None and audio.level_hz > 0:
        k = np.arange(n, dtype=np.float64)
        cyc = (audio.freq * t0) % 1.0 + k * (audio.freq / fs)
        if audio.tone_hz > 0 and audio.tone_dev_hz > 0:
            cyc += (audio.tone_dev_hz / (2 * np.pi * audio.tone_hz)) * np.sin(2 * np.pi * audio.tone_hz * (t0 + k / fs))
        f += np.float32(audio.level_hz) * LUT_POS.real[(cyc * _LUT_N).astype(np.int64) & (_LUT_N - 1)]
    if carrier_offset:
        f += np.float32(carrier_offset)
    ph = np.cumsum(f, dtype=np.float64)
    ph *= 1.0 / fs
    if phase0:
        ph += phase0
    return LUT_POS[(ph * _LUT_N).astype(np.int64) & (_LUT_N - 1)]
