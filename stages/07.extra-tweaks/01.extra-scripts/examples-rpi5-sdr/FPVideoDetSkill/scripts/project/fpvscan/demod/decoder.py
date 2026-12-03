"""VideoDecoder: FM composite video capture -> pictures."""
from __future__ import annotations

import time
from typing import List, Optional

import numpy as np

from ..types import Capture, Frame
from .frontend import Baseband, channelize, pick_decim
from .picture import PictureBuilder
from .standards import Standard, get_standard
from .sync import MIN_H_LOCK, analyze_sync

# Captures much wider than the signal are centred and band-limited first.
_CHANNELIZE_ABOVE = 24e6
_MIN_FS = 8e6


def recommended_capture(standard: Optional[str] = None, mode: str = "quality") -> dict:
    """Capture parameters the viewer should request for one picture.

    "quality"  20 MSPS, a little more than one frame: both fields are present,
               full vertical resolution. About 11 pictures/s for NTSC over the
               Pluto's usb backend (32 MB/s).
    "balanced" 14 MSPS, same duration. On the recorded signal the picture is
               almost indistinguishable from 20 MSPS (colour and lock are kept
               down to about 10 MSPS) and the buffers are 30 % smaller, about
               16 pictures/s. Evaluated by resampling recordings only: the
               radio's analog filter at this rate has not been tried.
    "fast"     20 MSPS, a little more than one field. Every pair of picture
               rows is covered at least once and the missing rows are
               interpolated: about 22 pictures/s, half the vertical resolution
               in most of the picture.

    With standard=None the PAL sizes are returned, which are long enough for
    NTSC too. Sample counts are FFT-friendly (7-smooth). The capture should be
    centred on the carrier to within about 2 MHz; `Frame.details
    ["carrier_offset_hz"]` reports the offset actually seen.
    """
    name = None if standard is None else standard.upper()
    if name not in (None, "NTSC", "PAL"):
        raise ValueError("standard must be 'NTSC', 'PAL' or None")
    ntsc = name == "NTSC"
    if mode == "quality":
        # NTSC frame 33.4 ms -> 36.0 ms; PAL frame 40 ms -> 42.2 ms.
        fs, bw, n = 20e6, 18e6, (720000 if ntsc else 843750)
    elif mode == "balanced":
        fs, bw, n = 14e6, 12.6e6, (504000 if ntsc else 590625)
    elif mode == "fast":
        # NTSC field 16.7 ms -> 18.4 ms; PAL field 20 ms -> 21.6 ms.
        fs, bw, n = 20e6, 18e6, (368640 if ntsc else 432000)
    else:
        raise ValueError("mode must be 'quality', 'balanced' or 'fast'")
    return {"fs": fs, "bw": bw, "n": n, "mode": mode, "duration_ms": 1e3 * n / fs}


class VideoDecoder:
    """Stateful decoder for FM-modulated composite video (NTSC or PAL).

    Parameters
    ----------
    standard : "NTSC", "PAL" or None (detect from the measured line rate).
    colour : decode chroma when the colour burst is clean; otherwise (or when
        False) the picture is monochrome.
    deinterlace : "weave" (default, both fields interleaved), "blend" (weave
        plus a light vertical filter that hides combing on motion) or "field"
        (one field only, line-doubled).
    polarity : +1 (sync tips at the lowest frequency), -1, or None to detect.
    saturation : colour gain applied after automatic chroma gain control.
    setup : black-level pedestal as a fraction of the blank-to-white span
        (0.075 for NTSC with 7.5 IRE setup, 0 for sources whose black is the
        blanking level). None (default) tracks it from the darkest picture
        content, limited to 0..7.5 IRE for NTSC and fixed at 0 for PAL.

    Output pictures are 640x480 for NTSC and 768x576 for PAL (square pixels, 4:3).

    `decode()` returns [] when the capture holds no video (no line sync) or
    less than one field of it. Each Frame carries:

    * `locked`  - line sync on at least 80 % of the lines, vertical sync found
      and (nearly) every picture row pair covered. An unlocked frame is still
      returned when line sync is marginal (55-80 %) or vertical sync is missing
      (the picture then rolls); treat it as "signal present, picture unreliable".
    * `quality` - 0..1 from line lock and sync-tip noise.
    * `colour`  - False when the burst is missing, noisy or the channel is too
      distorted for the hue to be trusted; the picture is then monochrome.
    * `details` - h_lock, v_lock, interlaced, line_rate_hz, jitter_ns, snr_db,
      polarity, carrier_offset_hz (retune by this much to centre the signal),
      sync_amplitude_hz, burst_rel, burst_jitter_deg, rows_filled, coverage,
      clicks, envelope_cv (multipath indicator), distorted, decode_ms.

    `last_info` holds the outcome of the latest call, including the reason
    when nothing was returned. One decoder serves one signal; call `reset()`
    (or make a new decoder) when the viewer moves to another frequency.
    """

    def __init__(self, standard: Optional[str] = None, colour: bool = True,
                 deinterlace: str = "weave", polarity: Optional[int] = None,
                 saturation: float = 1.0, declick: bool = True,
                 setup: Optional[float] = None):
        if deinterlace not in ("weave", "blend", "field"):
            raise ValueError("deinterlace must be 'weave', 'blend' or 'field'")
        self._forced_std = get_standard(standard)
        self._forced_pol = polarity if polarity in (1, -1) else None
        self.colour = bool(colour)
        self.deinterlace = deinterlace
        self.saturation = float(saturation)
        self.declick = bool(declick)
        self._forced_setup = None if setup is None else float(setup)
        self.last_info: dict = {}
        self.reset()

    # ------------------------------------------------------------------ #
    def reset(self) -> None:
        """Forget everything learned about the signal."""
        self._std: Optional[Standard] = self._forced_std
        self._std_votes = 0
        self._pol: Optional[int] = self._forced_pol
        self._pol_misses = 0
        self._amp: Optional[float] = None
        self._acc: Optional[float] = None
        self._dark: Optional[float] = None      # smoothed darkest picture level
        self._colour_score = 0.0
        self.last_info = {}

    @property
    def standard(self) -> Optional[str]:
        """Standard currently locked on (None until a signal has been decoded)."""
        return None if self._std is None else self._std.name

    @property
    def polarity(self) -> Optional[int]:
        return self._pol

    def _pedestal(self, pb: PictureBuilder, groups, std: Standard, good: bool) -> float:
        """Black level above blanking to subtract: forced, or tracked.

        Standard NTSC puts black 7.5 IRE above blanking; many cameras (the one
        on the air included) do not. The darkest picture content, smoothed over
        captures and limited to the standard pedestal, is taken as black.
        """
        if self._forced_setup is not None:
            return self._forced_setup
        if std.setup <= 0 or not groups:
            return 0.0
        if good:
            dark = pb.dark_level(groups[-1])
            self._dark = dark if self._dark is None else 0.8 * self._dark + 0.2 * dark
        if self._dark is None:
            return 0.0
        return float(np.clip(self._dark, 0.0, std.setup))

    # ------------------------------------------------------------------ #
    def decode(self, cap: Capture) -> List[Frame]:
        """Decode the complete pictures contained in one capture."""
        t_start = time.perf_counter()
        info = {"locked": False, "reason": ""}
        self.last_info = info
        iq = np.asarray(cap.iq)
        fs = float(cap.fs)
        if fs < _MIN_FS or len(iq) < int(0.004 * fs):
            info["reason"] = "capture too short or sample rate too low"
            return []
        shift = 0.0
        if fs > _CHANNELIZE_ABOVE:
            iq, fs, shift = channelize(iq, fs)
        bb = Baseband(iq, fs, declick=self.declick)
        dec_s = pick_decim(fs, 4.5e6)
        s = bb.lowpass(1.0e6, 2.0e6, decim=dec_s)

        sync = analyze_sync(s, fs / dec_s, dec_s, standard=self._forced_std, polarity=self._pol)
        if (sync is None or sync.h_lock < MIN_H_LOCK) and self._pol is not None and self._forced_pol is None:
            # The remembered polarity may be stale: after a few misses look at both.
            self._pol_misses += 1
            if self._pol_misses >= 3:
                alt = analyze_sync(s, fs / dec_s, dec_s, standard=self._forced_std, polarity=None)
                if alt is not None and alt.h_lock >= MIN_H_LOCK:
                    sync = alt
        if sync is None or sync.h_lock < MIN_H_LOCK:
            info["reason"] = "no line sync"
            info["h_lock"] = 0.0 if sync is None else sync.h_lock
            info["decode_ms"] = 1e3 * (time.perf_counter() - t_start)
            return []
        self._pol_misses = 0

        # Remember what the signal looks like.
        if self._forced_pol is None:
            self._pol = sync.polarity
        if self._forced_std is None:
            if self._std is None or self._std is sync.std:
                self._std, self._std_votes = sync.std, 0
            else:
                self._std_votes += 1
                if self._std_votes >= 2:
                    self._std, self._std_votes = sync.std, 0
                    self._amp = self._acc = self._dark = None

        pb = PictureBuilder(bb, sync, want_colour=self.colour, amp_hint=None, acc_hint=None)
        lev = pb.levels
        good = sync.h_lock >= 0.8 and sync.v_lock
        # Smooth the gains across captures; the levels themselves are per capture.
        if good:
            self._amp = lev.amp if self._amp is None else 0.7 * self._amp + 0.3 * lev.amp
            if lev.colour_ok:
                self._acc = pb.acc_measured if self._acc is None else 0.8 * self._acc + 0.2 * pb.acc_measured
        if self._amp is not None and abs(lev.amp - self._amp) < 0.25 * self._amp:
            pb.amp = self._amp
        if self._acc is not None:
            pb.acc = self._acc
        # Colour comes and goes with hysteresis rather than flickering frame by frame.
        self._colour_score = 0.6 * self._colour_score + 0.4 * (1.0 if lev.colour_ok else 0.0)
        if lev.colour_ok and self._colour_score < 0.35:
            pb.levels.colour_ok = False

        frames: List[Frame] = []
        snr_q = float(np.clip((sync.snr_db - 12.0) / 24.0, 0.0, 1.0))
        h_q = float(np.clip((sync.h_lock - MIN_H_LOCK) / (0.95 - MIN_H_LOCK), 0.0, 1.0))
        groups = pb.groups()
        setup = self._pedestal(pb, groups, sync.std, good)
        for lines in groups:
            pic = pb.render(lines, deinterlace=self.deinterlace, setup=setup,
                            saturation=self.saturation)
            if pic is None or pic.coverage < 0.9:
                continue                      # less than one field of picture lines
            locked = bool(good and pic.coverage >= 0.97)
            quality = h_q * (0.25 + 0.75 * snr_q) * (1.0 if sync.v_lock else 0.3) * min(1.0, pic.coverage)
            if pb.distorted:
                quality *= 0.6                # severe multipath: levels are approximate, no colour
            t_frame = cap.t - (len(cap.iq) / cap.fs - pic.t_offset) if cap.t else 0.0
            frames.append(Frame(
                image=pic.image, standard=sync.std.name, t=float(t_frame), colour=pic.colour,
                locked=locked, quality=float(np.clip(quality, 0.0, 1.0)),
                details={
                    "h_lock": round(sync.h_lock, 4),
                    "v_lock": bool(sync.v_lock),
                    "interlaced": bool(sync.interlaced),
                    "line_rate_hz": round(sync.line_rate, 2),
                    "jitter_ns": round(sync.jitter_us * 1e3, 1),
                    "snr_db": round(sync.snr_db, 1),
                    "polarity": int(sync.polarity),
                    "carrier_offset_hz": float(bb.dc + shift),
                    "sync_amplitude_hz": float(lev.amp),
                    "burst_rel": float(lev.burst / (0.25 * lev.amp)) if lev.amp > 0 else 0.0,
                    "burst_jitter_deg": float(np.degrees(lev.burst_jitter)),
                    "rows_filled": round(pic.rows_filled, 3),
                    "coverage": round(pic.coverage, 3),
                    "clicks": int(bb.clicks),
                    "envelope_cv": round(bb.envelope_cv, 3),
                    "distorted": bool(pb.distorted),
                    "setup": float(setup),
                    "deinterlace": self.deinterlace,
                },
            ))
        ms = 1e3 * (time.perf_counter() - t_start)
        for f in frames:
            f.details["decode_ms"] = round(ms / max(len(frames), 1), 2)
        info.update(locked=bool(frames and frames[-1].locked), h_lock=sync.h_lock, v_lock=sync.v_lock,
                    standard=sync.std.name, snr_db=sync.snr_db, decode_ms=ms, frames=len(frames),
                    reason="" if frames else "no complete picture")
        return frames
