"""Sweep the FPV bands and turn the result into classified detections.

The sweep steps the receiver across each range in hops of one wide burst
capture each (61.44 MSPS, 56 MHz analog bandwidth, the middle 40 MHz kept),
computes a time-resolved spectrum per hop and stitches the hops together.
Three traces come out of it: the time-averaged spectrum, a low-percentile
trace that only continuous signals survive, and a max-hold trace that shows
bursts. All power values are in dB relative to ADC full scale minus the
receiver gain in dB ("dBFS referred to 0 dB gain"), which makes hops taken
at different gains comparable.

`scan()` is the one-call entry point: sweep, find candidates, confirm and
classify each by retuning onto it.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from .channels import SCAN_RANGES
from .detect import Candidate, HANN_ENBW_BINS, _smooth, find_candidates, frame_psd, low_trace
from .types import Capture, Detection, KIND_ANALOG, KIND_DIGITAL, Spectrum

ProgressFn = Callable[[str, float, Optional[Spectrum]], None]

DEFAULT_RANGES: List[Tuple[float, float]] = [SCAN_RANGES["5.8G"], SCAN_RANGES["2.4G"], SCAN_RANGES["1.2G"]]


def default_sweep_gain(fc: float) -> float:
    """Sweep gain in dB. High enough that the receiver's own noise figure is
    close to its best, low enough to leave ~35 dB above the noise before the
    ADC clips. Hops that clip anyway are repeated at lower gain."""
    return 50.0 if fc < 1.5e9 else 58.0


def max_gain(fc: float) -> float:
    """Top of the AD936x manual gain table for the band `fc` is in, dB."""
    if fc < 1.3e9:
        return 73.0
    if fc < 4.0e9:
        return 71.0
    return 62.0


def gain_request(gain: float, fc: float) -> float:
    """Gain value to pass to `RadioSource.capture`.

    Whole dB, limited to what the band supports, plus a quarter dB. The
    fraction is a workaround: PlutoSource skips the hardware write when the
    requested gain equals the one it last set, but the AD936x silently changes
    the actual gain when the LO crosses a gain-table boundary (1.3 and 4 GHz),
    after which the gain reported in the Capture is wrong. A request that never
    equals the stored whole-dB value is always written, and reported correctly.
    """
    return float(int(round(min(max(gain, 0.0), max_gain(fc))))) + 0.25


@dataclass
class HopInfo:
    fc: float
    f_lo: float
    f_hi: float
    gain: float
    clipped_fraction: float
    attempts: int
    range_index: int
    floor_db: float = 0.0


@dataclass
class SweepSpectrum(Spectrum):
    """A `Spectrum` plus what the detector needs to interpret it."""
    floor_db: Optional[np.ndarray] = None     # per-bin local noise floor, same reference as psd_db
    gain_db: Optional[np.ndarray] = None      # receiver gain each bin was measured at
    rbw_hz: float = 0.0                       # bin spacing
    enbw_bins: float = HANN_ENBW_BINS         # window noise bandwidth in bins
    hops: List[HopInfo] = field(default_factory=list)
    ranges: List[Tuple[float, float]] = field(default_factory=list)
    complete: bool = True
    frames: List["HopFrames"] = field(default_factory=list, repr=False)

    def band_duty(self, f_lo: float, f_hi: float) -> Optional[float]:
        """Fraction of the sweep dwell during which [f_lo, f_hi] held a signal,
        from the total power in the band per time frame. Unlike a per-bin
        statistic this is right for FM, whose carrier wanders across the band.
        Returns None if no hop covers the band."""
        best = None
        for fr in self.frames:
            nsb = fr.power.shape[1]
            lo = fr.f_start
            hi = lo + nsb * fr.width
            overlap = min(f_hi, hi) - max(f_lo, lo)
            if overlap <= 0 and not (lo <= 0.5 * (f_lo + f_hi) < hi):
                continue
            if best is None or overlap > best[0]:
                best = (overlap, fr)
        if best is None:
            return None
        fr = best[1]
        nsb = fr.power.shape[1]
        a = int(np.clip(np.floor((f_lo - fr.f_start) / fr.width), 0, nsb - 1))
        b = int(np.clip(np.ceil((f_hi - fr.f_start) / fr.width), a + 1, nsb))
        p_t = fr.power[:, a:b].sum(axis=1).astype(np.float64)
        nb = float(fr.bins[a:b].sum())
        noise = fr.floor_bin * nb
        if noise <= 0 or len(p_t) < 8:
            return None
        on_level = float(np.percentile(p_t, 99))
        if on_level < noise * (1.12 + 4.0 / np.sqrt(nb)):
            return 0.0
        thr = max(np.sqrt(noise * on_level), noise * (1.0 + 3.0 / np.sqrt(nb)))
        return float(np.mean(p_t > thr))


@dataclass
class ScanResult:
    spectrum: SweepSpectrum
    detections: List[Detection]
    candidates: List[Candidate] = field(default_factory=list)
    rejected: List[dict] = field(default_factory=list)   # candidates not confirmed on retune, with the reason
    sweep_seconds: float = 0.0
    classify_seconds: float = 0.0
    t: float = 0.0

    def to_json(self) -> dict:
        return {
            "t": self.t,
            "sweep_seconds": round(self.sweep_seconds, 3),
            "classify_seconds": round(self.classify_seconds, 3),
            "noise_floor_db": round(float(self.spectrum.noise_floor_db), 1),
            "ranges_mhz": [[lo / 1e6, hi / 1e6] for lo, hi in self.spectrum.ranges],
            "detections": [d.to_json() for d in self.detections],
            "rejected": self.rejected,
        }


SUBBAND_BINS = 16     # time-resolved power is kept per ~1 MHz sub-band


@dataclass
class HopFrames:
    """Coarse time-frequency picture of one hop: power per ~1 MHz sub-band for
    every ~17 us frame of the dwell (linear, referred to 0 dB gain)."""
    f_start: float            # lower edge of the first sub-band, Hz
    width: float              # sub-band width, Hz
    bins: np.ndarray          # FFT bins in each sub-band (the last may be partial)
    power: np.ndarray         # [frames, sub-bands]
    floor_bin: float = 0.0    # noise floor per FFT bin (linear), set when the sweep is assembled


@dataclass
class _HopData:
    info: HopInfo
    freqs: np.ndarray
    mean: np.ndarray      # linear, referred to 0 dB gain
    low: np.ndarray
    peak: np.ndarray
    frames: Optional[HopFrames] = None


class Scanner:
    """Wideband sweep over one or more frequency ranges.

    radio      any RadioSource
    ranges     list of (f_lo_hz, f_hi_hz); default: 5.8 GHz, 2.4 GHz, 1.2 GHz
    fs, bw     sample rate and analog bandwidth of each hop
    step       spectrum kept per hop (the outer part of each capture is
               discarded because of filter roll-off and aliasing)
    n          samples per hop
    nfft       FFT length; fs/nfft is the resolution of the stitched spectrum
    gain       dB, or a function of the hop centre frequency
    """

    def __init__(self, radio, ranges: Optional[Sequence[Tuple[float, float]]] = None,
                 fs: float = 61.44e6, bw: float = 56e6, step: float = 44e6,
                 n: int = 1 << 17, nfft: int = 1024, gain=default_sweep_gain,
                 clip_retries: int = 2, clip_backoff_db: float = 12.0,
                 clip_tolerance: float = 1e-3, min_gain: float = 0.0):
        self.radio = radio
        self.ranges = [(float(lo), float(hi)) for lo, hi in (ranges if ranges else DEFAULT_RANGES)]
        lim = getattr(radio, "limits", None)
        if lim is not None:
            fs = min(fs, lim.fs_max)
            bw = min(bw, lim.bw_max)
            n = min(n, lim.max_samples)
        self.fs, self.bw = float(fs), float(bw)
        self.n, self.nfft = int(n), int(nfft)
        self.rbw = self.fs / self.nfft
        # `step` is the most spectrum kept from one hop. 44 of 61.44 MHz keeps the
        # part of the passband that is flat to about 1 dB.
        self.max_step = min(float(step), 0.72 * self.fs)
        self._gain = gain
        self.clip_retries = int(clip_retries)
        self.clip_backoff_db = float(clip_backoff_db)
        self.clip_tolerance = float(clip_tolerance)
        self.min_gain = float(min_gain)

    # -- planning -------------------------------------------------------------
    def plan(self) -> List[Tuple[float, float, float, int]]:
        """Hops as (fc, f_lo, f_hi, range_index); [f_lo, f_hi) is the part kept.
        Each range is divided into equal hops on the spectrum's bin grid."""
        lim = getattr(self.radio, "limits", None)
        hops = []
        for ri, (lo, hi) in enumerate(self.ranges):
            if hi <= lo:
                continue
            count = int(np.ceil((hi - lo) / self.max_step - 1e-9))
            bins = int(np.ceil((hi - lo) / count / self.rbw - 1e-9))
            bins += bins % 2
            step = bins * self.rbw
            for k in range(count):
                f0 = lo + k * step
                f1 = min(f0 + step, hi)
                fc = f0 + 0.5 * step
                if lim is not None:
                    fc = min(max(fc, lim.fc_min), lim.fc_max)
                hops.append((fc, f0, f1, ri))
        return hops

    def gain_for(self, fc: float) -> float:
        return float(self._gain(fc)) if callable(self._gain) else float(self._gain)

    # -- one hop --------------------------------------------------------------
    def _capture_hop(self, fc: float) -> Tuple[Capture, float, int]:
        gain = self.gain_for(fc)
        attempts = 0
        while True:
            attempts += 1
            cap = capture_checked(self.radio, fc, self.fs, self.bw, self.n, gain_request(gain, fc))
            frac = clipped_fraction(cap)
            if frac <= self.clip_tolerance or attempts > self.clip_retries or cap.gain <= self.min_gain:
                return cap, frac, attempts
            gain = max(cap.gain - self.clip_backoff_db, self.min_gain)

    def _hop(self, fc: float, f_lo: float, f_hi: float, ri: int) -> _HopData:
        cap, frac, attempts = self._capture_hop(fc)
        nfft = self.nfft
        rbw = cap.fs / nfft
        p = frame_psd(cap.iq, nfft)
        scale = 10.0 ** (-cap.gain / 10.0)
        f = cap.fc + (np.arange(nfft) - nfft // 2) * rbw
        # keep the bins whose centres fall in [f_lo, f_hi), on a grid common to all hops
        # (quarter-bin tolerance: the device may report its rate a hertz off, as it
        # does at 20 MSPS, and an exact comparison would then drop or duplicate
        # the bin on each hop boundary)
        tol = 0.25 * rbw
        keep = (f >= f_lo - tol) & (f < f_hi - tol) & (np.abs(f - cap.fc) <= 0.45 * cap.fs)
        mean = p.mean(axis=0)[keep].astype(np.float64) * scale
        low = low_trace(p)[keep].astype(np.float64) * scale
        peak = p.max(axis=0)[keep].astype(np.float64) * scale
        info = HopInfo(fc=cap.fc, f_lo=f_lo, f_hi=f_hi, gain=cap.gain, clipped_fraction=frac,
                       attempts=attempts, range_index=ri)
        frames = None
        if keep.any():
            sm = 10.0 * np.log10(np.maximum(_smooth(low, 9), 1e-30))
            info.floor_db = float(np.percentile(sm, 10))
            pk = p[:, keep]
            nsb = int(np.ceil(pk.shape[1] / SUBBAND_BINS))
            pad = nsb * SUBBAND_BINS - pk.shape[1]
            if pad:
                pk = np.concatenate([pk, np.zeros((pk.shape[0], pad), dtype=pk.dtype)], axis=1)
            nb = np.full(nsb, SUBBAND_BINS)
            nb[-1] -= pad
            frames = HopFrames(f_start=float(f[keep][0] - 0.5 * rbw), width=SUBBAND_BINS * rbw, bins=nb,
                               power=pk.reshape(pk.shape[0], nsb, SUBBAND_BINS).sum(axis=2) * np.float32(scale))
        return _HopData(info=info, freqs=f[keep], mean=mean, low=low, peak=peak, frames=frames)

    # -- assembly ---------------------------------------------------------------
    def _assemble(self, hops: List[_HopData], complete: bool) -> SweepSpectrum:
        hops = [h for h in hops if len(h.freqs)]
        if not hops:
            return SweepSpectrum(freqs=np.zeros(0), psd_db=np.zeros(0), ranges=list(self.ranges),
                                 rbw_hz=self.rbw, complete=complete, t=time.time())
        # Noise floor per hop. Hops taken at the same gain in the same range share
        # a receiver noise level, so a hop whose own estimate is far above its
        # group (it is full of signal) is capped near the group's.
        groups = {}
        for h in hops:
            groups.setdefault((h.info.range_index, round(h.info.gain)), []).append(h.info.floor_db)
        floors = []
        for h in hops:
            own = h.info.floor_db
            grp = groups[(h.info.range_index, round(h.info.gain))]
            if len(grp) >= 3:
                med = float(np.median(grp))
                own = min(own, med + 3.0)
            floors.append(own)
        freqs = np.concatenate([h.freqs for h in hops])
        order = np.argsort(freqs, kind="stable")

        def cat(parts):
            return np.concatenate(parts)[order]

        to_db = lambda x: 10.0 * np.log10(np.maximum(x, 1e-30))
        floor = cat([np.full(len(h.freqs), fl) for h, fl in zip(hops, floors)])
        for h, fl in zip(hops, floors):
            if h.frames is not None:
                h.frames.floor_bin = 10.0 ** (fl / 10.0)
        return SweepSpectrum(
            freqs=freqs[order],
            psd_db=to_db(cat([h.mean for h in hops])),
            psd_min_db=to_db(cat([h.low for h in hops])),
            psd_max_db=to_db(cat([h.peak for h in hops])),
            noise_floor_db=float(np.median(floor)),
            t=time.time(),
            floor_db=floor,
            gain_db=cat([np.full(len(h.freqs), h.info.gain) for h in hops]),
            rbw_hz=self.rbw,
            hops=[h.info for h in hops],
            ranges=list(self.ranges),
            complete=complete,
            frames=[h.frames for h in hops if h.frames is not None],
        )

    def sweep(self, progress: Optional[ProgressFn] = None) -> SweepSpectrum:
        """One pass over all ranges. `progress("sweep", fraction, spectrum_so_far)`
        is called after every hop."""
        plan = self.plan()
        hops: List[_HopData] = []
        for i, (fc, f_lo, f_hi, ri) in enumerate(plan):
            hops.append(self._hop(fc, f_lo, f_hi, ri))
            if progress is not None:
                progress("sweep", (i + 1) / len(plan), self._assemble(hops, complete=False))
        return self._assemble(hops, complete=True)


def capture_checked(radio, fc: float, fs: float, bw: float, n: int, gain, retries: int = 3) -> Capture:
    """`radio.capture(..., fresh=True)`, repeated if the source hands back an
    empty or badly short buffer. The Pluto does that now and then over the
    network backend (4 of 600 captures in one test; never seen over usb)."""
    need = min(int(n) // 4, 16 * 1024)
    cap = None
    for _ in range(retries + 1):
        cap = radio.capture(fc, fs, bw, n, gain=gain, fresh=True)
        if len(cap.iq) >= need:
            return cap
    raise RuntimeError(f"radio returned {0 if cap is None else len(cap.iq)} samples at {fc / 1e6:.1f} MHz "
                       f"after {retries + 1} attempts")


def clipped_fraction(cap: Capture, level: float = 2040.0) -> float:
    """Fraction of samples with I or Q at the ADC rails."""
    if not cap.clipped:
        return 0.0
    iq = cap.iq
    return float(np.mean((np.abs(iq.real) >= level) | (np.abs(iq.imag) >= level)))


def scan(radio, ranges: Optional[Sequence[Tuple[float, float]]] = None,
         progress: Optional[ProgressFn] = None, max_candidates: int = 12,
         min_bw_hz: float = 0.7e6, include_narrowband: bool = False,
         on_detection: Optional[Callable[[Detection], None]] = None,
         scanner: Optional[Scanner] = None, **scanner_kwargs) -> ScanResult:
    """Sweep, find candidates, confirm and classify them.

    Returns a `ScanResult`; `.detections` is sorted analog video first, then
    probable digital video, then everything else, strongest first within each.
    `progress(stage, fraction, spectrum_so_far)` is called per hop during the
    sweep ("sweep"), per candidate during classification ("classify"), and
    once at the end ("done"). `on_detection(detection)` is called as soon as
    each signal is confirmed; wide continuous candidates are classified first,
    so an analog video feed is normally announced right after the sweep, well
    before the rest of the candidates have been looked at.

    Video is never narrow, so candidates under `min_bw_hz` are not retuned to,
    and things that turn out to be discrete carriers are left out of the
    detections; both are listed in `.rejected`. `include_narrowband=True`
    classifies and reports them as well.
    """
    from .classify import capture_params, classify_ex, drop_aliases, merge_detections

    sc = scanner if scanner is not None else Scanner(radio, ranges, **scanner_kwargs)
    t0 = time.perf_counter()
    spectrum = sc.sweep(progress)
    t1 = time.perf_counter()
    found = find_candidates(spectrum, max_candidates=64)
    rejected: List[dict] = []
    cands = []
    for c in found:
        if c.bw < min_bw_hz and not include_narrowband:
            rejected.append(_rejection(c, "narrowband carrier, not classified"))
        else:
            cands.append(c)
    # Continuous and not narrow first: that is what a video link looks like.
    cands.sort(key=lambda c: (not c.continuous, c.bw < 1.5e6, -c.snr_db))
    for c in cands[max_candidates:]:
        rejected.append(_rejection(c, "not classified (candidate limit)"))
    cands = cands[:max_candidates]
    # Then group by capture sample rate, lowest first (the sort is stable, so
    # the priority order survives within a group): every step down in rate
    # costs the AD936x about a quarter of a second, a step up almost nothing.
    limits = getattr(radio, "limits", None)
    cands.sort(key=lambda c: capture_params(c.bw, limits)[0])

    detections: List[Detection] = []
    for i, cand in enumerate(cands):
        if progress is not None:
            progress("classify", i / max(len(cands), 1), spectrum)
        # a candidate lying inside something already confirmed is that signal's skirt or sideband
        if any(abs(cand.fc - d.fc) < 0.5 * d.bw for d in detections):
            rejected.append(_rejection(cand, "inside a confirmed signal"))
            continue
        det, info = classify_ex(radio, cand)
        if det is None:
            rejected.append(_rejection(cand, info.get("reason", "")))
        elif det.details.get("narrowband") and not include_narrowband:
            rejected.append(_rejection(cand, det.label))
        else:
            detections.append(det)
            if on_detection is not None:
                on_detection(det)
    detections, aliases = drop_aliases(merge_detections(detections))
    for d in aliases:
        rejected.append({"fc_mhz": round(d.fc / 1e6, 3), "bw_mhz": round(d.bw / 1e6, 3),
                         "snr_db": round(float(d.snr_db), 1), "reason": "sampling alias of a stronger video signal"})
    detections = sort_detections(detections)
    t2 = time.perf_counter()
    if progress is not None:
        progress("done", 1.0, spectrum)
    return ScanResult(spectrum=spectrum, detections=detections, candidates=cands, rejected=rejected,
                      sweep_seconds=t1 - t0, classify_seconds=t2 - t1, t=time.time())


def _rejection(c: Candidate, reason: str) -> dict:
    return {"fc_mhz": round(float(c.fc) / 1e6, 3), "bw_mhz": round(float(c.bw) / 1e6, 3),
            "snr_db": round(float(c.snr_db), 1), "reason": reason}


def sort_detections(dets: List[Detection]) -> List[Detection]:
    rank = {KIND_ANALOG: 0, KIND_DIGITAL: 1}
    return sorted(dets, key=lambda d: (rank.get(d.kind, 2), -d.power_db))


# --------------------------------------------------------------------------- #
# Recording a scan for offline replay, and a small command-line tool
# --------------------------------------------------------------------------- #
class RecordingRadio:
    """Wraps a RadioSource and saves every capture it delivers, so a whole scan
    can be replayed later with `fpvscan.radio.ReplaySource(directory)`."""

    def __init__(self, radio, directory: str):
        self.radio = radio
        self.directory = directory
        self.limits = radio.limits
        self._count = 0
        os.makedirs(directory, exist_ok=True)

    def capture(self, fc, fs, bw, n, gain=None, fresh=True) -> Capture:
        from .radio import save_capture

        cap = self.radio.capture(fc, fs, bw, n, gain=gain, fresh=fresh)
        name = f"{self._count:03d}_{cap.fc / 1e6:.2f}MHz_{cap.fs / 1e6:.2f}Msps"
        save_capture(cap, os.path.join(self.directory, name))
        self._count += 1
        return cap

    def close(self) -> None:
        self.radio.close()


def format_detections(dets: List[Detection]) -> str:
    if not dets:
        return "  (no signals)"
    lines = []
    for d in dets:
        ch = f"{d.channel}" if d.channel else "-"
        lines.append(f"  {d.fc / 1e6:9.2f} MHz  ch {ch:<8s} bw {d.bw / 1e6:5.1f} MHz  snr {d.snr_db:5.1f} dB  "
                     f"duty {d.duty_cycle:4.2f}  conf {d.confidence:4.2f}  {d.kind:<13s} {d.label}")
    return "\n".join(lines)


def _parse_ranges(text: Optional[str]):
    if not text:
        return None
    out = []
    for part in text.split(","):
        part = part.strip()
        if part in SCAN_RANGES:
            out.append(SCAN_RANGES[part])
        else:
            lo, hi = part.split("-")
            out.append((float(lo) * 1e6, float(hi) * 1e6))
    return out


def main(argv=None) -> int:
    import argparse
    import json

    from . import DEFAULT_URI

    ap = argparse.ArgumentParser(prog="python -m fpvscan.scan",
                                 description="Sweep the FPV bands and list classified signals.")
    ap.add_argument("--uri", default=DEFAULT_URI, help="Pluto URI (default %(default)s)")
    ap.add_argument("--no-usb", action="store_true", help="stay on the given URI instead of the faster usb backend")
    ap.add_argument("--replay", metavar="DIR", help="replay recorded captures instead of using the radio")
    ap.add_argument("--record", metavar="DIR", help="save every capture of the (first) scan to DIR")
    ap.add_argument("--ranges", help="comma list of 5.8G,2.4G,1.2G or lo-hi in MHz (default: all three)")
    ap.add_argument("--repeat", type=int, default=1, help="number of scans")
    ap.add_argument("--json", metavar="FILE", help="write the last scan result as JSON")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    if args.replay:
        from .radio import ReplaySource
        radio = ReplaySource(args.replay)
    else:
        from .radio import PlutoSource
        radio = PlutoSource(args.uri, prefer_usb=not args.no_usb)
        if not args.quiet:
            print(f"radio: {radio.uri}")
    ranges = _parse_ranges(args.ranges)
    stats = {"scans": 0, "with_analog": 0, "analog": {}, "sweep": [], "classify": []}
    result = None
    try:
        for i in range(args.repeat):
            src = RecordingRadio(radio, args.record) if (args.record and i == 0) else radio
            result = scan(src, ranges)
            stats["scans"] += 1
            stats["sweep"].append(result.sweep_seconds)
            stats["classify"].append(result.classify_seconds)
            analog = [d for d in result.detections if d.kind == KIND_ANALOG]
            stats["with_analog"] += bool(analog)
            for d in analog:
                key = f"{d.fc / 1e6:.1f} MHz {d.channel} {d.standard}"
                stats["analog"][key] = stats["analog"].get(key, 0) + 1
            if not args.quiet:
                print(f"scan {i + 1}: sweep {result.sweep_seconds:.2f} s ({len(result.spectrum.hops)} hops), "
                      f"classify {result.classify_seconds:.2f} s ({len(result.candidates)} candidates, "
                      f"{len(result.rejected)} rejected), floor {result.spectrum.noise_floor_db:.1f} dB")
                print(format_detections(result.detections))
    finally:
        radio.close()
    if args.repeat > 1:
        print(f"{stats['scans']} scans, {stats['with_analog']} with analog video; "
              f"sweep median {np.median(stats['sweep']):.2f} s, classify median {np.median(stats['classify']):.2f} s")
        for key, cnt in sorted(stats["analog"].items()):
            print(f"  analog video at {key}: {cnt} scans")
    if args.json and result is not None:
        with open(args.json, "w") as fh:
            json.dump(result.to_json(), fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
