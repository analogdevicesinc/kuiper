"""Shared data types. These are the contract between the radio layer, the
scanner/detector, the video demodulator and the front ends."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol, runtime_checkable

import numpy as np

# Signal classes reported to the user.
KIND_ANALOG = "analog_video"      # FM composite video, demodulable to a picture
KIND_DIGITAL = "digital_video"    # probable digital video link, detected but not decoded
KIND_OTHER = "other"              # Wi-Fi, Bluetooth, unknown carriers, ...


@dataclass
class Capture:
    """One contiguous burst of complex baseband samples from the receiver.

    `iq` is complex64 in raw ADC counts (full scale is about +/-2047 per rail).
    Samples inside one Capture are gap-free; consecutive Captures are not
    contiguous with each other.
    """
    iq: np.ndarray
    fc: float            # centre (LO) frequency, Hz
    fs: float            # sample rate, Hz
    bw: float            # analog RF bandwidth, Hz
    gain: float          # receiver gain used, dB
    t: float = 0.0       # time.time() when the burst was read
    clipped: bool = False

    @property
    def duration(self) -> float:
        return len(self.iq) / self.fs


@dataclass
class RadioLimits:
    fc_min: float = 70e6
    fc_max: float = 6000e6
    fs_min: float = 2.084e6
    fs_max: float = 61.44e6
    bw_max: float = 56e6
    max_samples: int = 1 << 22


@runtime_checkable
class RadioSource(Protocol):
    """Anything that can deliver Captures: the Pluto, a recording, a simulation."""
    limits: RadioLimits

    def capture(self, fc: float, fs: float, bw: float, n: int,
                gain: Optional[float] = None, fresh: bool = True) -> Capture:
        """Tune (if needed) and return `n` contiguous samples.

        gain=None lets the source choose the gain (auto-ranging on a retune).
        fresh=True guarantees every sample was taken after this call and after
        any retune; fresh=False may return the next queued buffer, which is
        faster for continuous viewing of one frequency.
        """
        ...

    def close(self) -> None: ...


@dataclass
class VideoProbe:
    """Result of testing a capture for analog composite video."""
    is_video: bool
    standard: Optional[str] = None        # "NTSC" | "PAL" | None
    line_rate_hz: float = 0.0             # measured horizontal rate
    score: float = 0.0                    # 0..1, line-rate periodicity of the FM-demodulated baseband
    polarity: int = 1                     # +1: sync tips at the lowest frequency, -1: inverted
    envelope_cv: float = 0.0              # std/mean of |iq|; ~0.1 for FM, ~0.5 for noise/OFDM
    carrier_offset_hz: float = 0.0        # mean instantaneous frequency relative to fc
    details: dict = field(default_factory=dict)


@dataclass
class Detection:
    """One signal found by the scanner."""
    fc: float                             # estimated centre frequency, Hz
    bw: float                             # occupied bandwidth, Hz
    power_db: float                       # in-band power, dB relative to ADC full scale at reference gain (see scanner)
    snr_db: float                         # in-band power over the local noise floor, dB
    kind: str = KIND_OTHER                # KIND_ANALOG | KIND_DIGITAL | KIND_OTHER
    label: str = ""                       # human-readable class, e.g. "Analog FM video (NTSC)"
    standard: Optional[str] = None        # "NTSC" | "PAL" for analog video
    channel: Optional[str] = None         # nearest FPV channel name, e.g. "R3"
    channel_fc: Optional[float] = None    # that channel's nominal centre, Hz
    confidence: float = 0.0               # 0..1
    duty_cycle: float = 1.0               # fraction of time the signal is on (bursty Wi-Fi is well below 1)
    details: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        d = {
            "fc_mhz": round(self.fc / 1e6, 3),
            "bw_mhz": round(self.bw / 1e6, 3),
            "power_db": round(float(self.power_db), 1),
            "snr_db": round(float(self.snr_db), 1),
            "kind": self.kind,
            "label": self.label,
            "standard": self.standard,
            "channel": self.channel,
            "channel_fc_mhz": None if self.channel_fc is None else round(self.channel_fc / 1e6, 3),
            "confidence": round(float(self.confidence), 3),
            "duty_cycle": round(float(self.duty_cycle), 3),
        }
        d["details"] = _jsonable(self.details)
        return d


@dataclass
class Spectrum:
    """Stitched power spectrum of one sweep."""
    freqs: np.ndarray                     # Hz, ascending
    psd_db: np.ndarray                    # time-averaged power per bin, dB (same reference as Detection.power_db)
    psd_min_db: Optional[np.ndarray] = None   # optional low-percentile-over-time trace: shows continuous signals only
    psd_max_db: Optional[np.ndarray] = None   # optional max-hold trace: shows bursts
    noise_floor_db: float = 0.0
    t: float = 0.0


@dataclass
class Frame:
    """One decoded video picture."""
    image: np.ndarray                     # uint8, HxWx3 RGB (monochrome pictures are replicated to 3 channels)
    standard: str = ""                    # "NTSC" | "PAL"
    t: float = 0.0
    colour: bool = False                  # True if chroma was decoded
    locked: bool = False                  # horizontal and vertical sync both found
    quality: float = 0.0                  # 0..1 sync/picture quality estimate
    details: dict = field(default_factory=dict)


def _jsonable(x):
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, np.ndarray):
        return x.tolist() if x.size <= 64 else f"<array {x.shape}>"
    if isinstance(x, (np.floating, np.integer, np.bool_)):
        return x.item()
    return x
