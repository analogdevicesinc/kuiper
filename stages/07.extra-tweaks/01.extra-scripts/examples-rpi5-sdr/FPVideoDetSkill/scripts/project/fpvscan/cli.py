"""Command line: `python -m fpvscan [gui|run|scan|record] ...`.

With no command the GUI starts. `run` is the headless pipeline: scan, classify,
then decode pictures from every analog feed (or the one given with --freq) and
write detections.json, spectrum.png and the frames as PNG.

Exit status of `run`: 0 when at least one analog feed was found and every feed
found gave at least one picture; 2 when there was no analog feed or one of them
gave no picture; 1 on an error (bad arguments, radio failure).
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import List, Optional

from . import DEFAULT_URI, __version__


def _add_source(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("signal source")
    g.add_argument("--uri", default=None,
                   help=f"IIO URI of the Pluto (default {DEFAULT_URI}); other devices are never auto-selected")
    g.add_argument("--sim", action="store_true", help="use the built-in simulated scene instead of hardware")
    g.add_argument("--replay", metavar="PATH", help="replay recorded captures from a file or directory")
    g.add_argument("--band", action="append", metavar="NAME",
                   help="band to scan: 5.8G, 2.4G or 1.2G (repeatable; default all three)")
    g.add_argument("--range", action="append", metavar="LO:HI", dest="ranges",
                   help="extra scan range in MHz, e.g. 5600:5950 (repeatable)")
    g.add_argument("-v", "--verbose", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fpvscan", description="Scan for, detect and demodulate FPV drone video.")
    ap.add_argument("--version", action="version", version=f"fpvscan {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="desktop application (default)")
    _add_source(g)
    g.add_argument("--mode", default="quality", choices=["quality", "balanced", "fast"],
                   help="viewer mode: quality (full frame, 20 MSPS), balanced (full frame, 14 MSPS) "
                        "or fast (one field per picture)")
    g.add_argument("--screenshot", metavar="PNG", help="save a screenshot of the window after --after seconds, then quit")
    g.add_argument("--after", type=float, default=12.0, help="seconds to run before --screenshot (default 12)")

    r = sub.add_parser("run", help="headless: scan, classify, decode frames to PNG")
    _add_source(r)
    r.add_argument("--out", default="out/run", help="output directory (default out/run)")
    r.add_argument("--frames", type=int, default=8, help="pictures to save per analog feed (default 8)")
    r.add_argument("--freq", type=float, metavar="MHZ", help="skip the scan and decode this frequency")
    r.add_argument("--standard", choices=["NTSC", "PAL"], help="with --freq: force the video standard")
    r.add_argument("--mode", default="quality", choices=["quality", "balanced", "fast"],
                   help="viewer mode: quality (full frame, 20 MSPS), balanced (full frame, 14 MSPS) "
                        "or fast (one field per picture)")
    r.add_argument("--mono", action="store_true", help="monochrome decode only")
    r.add_argument("--scans", type=int, default=1, help="repeat the scan this many times (statistics)")
    r.add_argument("--timeout", type=float, default=30.0, help="seconds to keep trying per feed (default 30)")

    s = sub.add_parser("scan", help="headless: one sweep, print and optionally save the detections")
    _add_source(s)
    s.add_argument("--json", metavar="FILE", help="write detections as JSON")
    s.add_argument("--plot", metavar="PNG", help="write the sweep spectrum as PNG")
    s.add_argument("--scans", type=int, default=1, help="repeat the scan this many times")

    c = sub.add_parser("record", help="record raw IQ bursts to disk")
    _add_source(c)
    c.add_argument("--freq", type=float, required=True, metavar="MHZ")
    c.add_argument("--fs", type=float, default=20.0, metavar="MSPS")
    c.add_argument("--bw", type=float, default=None, metavar="MHZ")
    c.add_argument("--samples", type=int, default=1 << 21)
    c.add_argument("--count", type=int, default=1)
    c.add_argument("--gain", type=float, default=None, help="dB (default: auto)")
    c.add_argument("--out", default="recordings/rec", help="output path prefix")
    return ap


class CliError(Exception):
    """A problem to report to the user in one line, without a traceback."""


def _open(args):
    """Validate the arguments, then open the radio (in that order, so a typo
    never costs a connection attempt)."""
    from .session import Session, open_radio, parse_ranges
    try:
        ranges = parse_ranges(args.band, args.ranges)
    except ValueError as exc:
        raise CliError(str(exc)) from None
    try:
        radio, desc = open_radio(uri=args.uri, sim=args.sim, replay=args.replay, verbose=args.verbose)
    except (OSError, RuntimeError, ValueError) as exc:
        what = "the simulated scene" if args.sim else (args.replay or args.uri or DEFAULT_URI)
        raise CliError(f"could not open {what}: {exc}") from None
    return radio, desc, ranges, Session


def _progress_printer(verbose: bool):
    last = {"t": 0.0}

    def cb(stage, fraction, spectrum=None):
        if not verbose:
            return
        now = time.time()
        if now - last["t"] > 0.5 or fraction >= 1.0:
            last["t"] = now
            print(f"  {stage}: {100 * fraction:3.0f}%", file=sys.stderr, flush=True)
    return cb


def cmd_scan(args) -> int:
    from .report import detections_json, detections_table, render_spectrum_png, write_json
    radio, desc, ranges, Session = _open(args)
    ses = Session(radio, ranges)
    try:
        print(f"Source: {desc}")
        times, with_video = [], 0
        for i in range(max(args.scans, 1)):
            res = ses.scan(_progress_printer(args.verbose))
            times.append(ses.scan_seconds)
            with_video += bool(ses.analog_feeds())
            print(f"\nScan {i + 1}: {ses.scan_seconds:.1f} s", flush=True)
            print(detections_table(res.detections), flush=True)
        if len(times) > 1:
            print(f"\n{len(times)} scans: mean {sum(times) / len(times):.1f} s, fastest {min(times):.1f} s, "
                  f"slowest {max(times):.1f} s; analog video reported in {with_video} of {len(times)}")
        if args.json:
            write_json(args.json, detections_json(res.detections, source=desc, scan_seconds=round(ses.scan_seconds, 2),
                                                  ranges_mhz=[[lo / 1e6, hi / 1e6] for lo, hi in ranges]))
            print(f"\nWrote {args.json}")
        if args.plot:
            render_spectrum_png(res.spectrum, res.detections, args.plot, title="FPV band sweep")
            print(f"Wrote {args.plot}")
    finally:
        ses.close()
    return 0


def cmd_run(args) -> int:
    from PIL import Image

    from .channels import nearest_channel
    from .report import detections_json, detections_table, render_spectrum_png, write_json
    from .types import KIND_ANALOG, KIND_OTHER, Detection
    radio, desc, ranges, Session = _open(args)
    ses = Session(radio, ranges, mode=args.mode, colour=not args.mono)
    os.makedirs(args.out, exist_ok=True)
    frames_dir = os.path.join(args.out, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    json_path = os.path.join(args.out, "detections.json")
    summary = {"source": desc, "feeds": []}
    detections: List[Detection] = []

    def save_json():
        write_json(json_path, detections_json(detections, ranges_mhz=[[lo / 1e6, hi / 1e6] for lo, hi in ranges],
                                              **summary))

    failed = False
    try:
        print(f"Source: {desc}")
        if args.freq is not None:
            name, nominal = nearest_channel(args.freq * 1e6)
            feeds = [Detection(fc=args.freq * 1e6, bw=0.0, power_db=0.0, snr_db=0.0, kind=KIND_ANALOG,
                               label="Given with --freq, not scanned", standard=args.standard,
                               channel=name, channel_fc=nominal)]
            detections = feeds
            summary["scanned"] = False
        else:
            stats = []
            for i in range(max(args.scans, 1)):
                res = ses.scan(_progress_printer(args.verbose))
                stats.append((ses.scan_seconds, [d.to_json() for d in res.detections]))
                print(f"\nScan {i + 1}: {ses.scan_seconds:.1f} s")
                print(detections_table(res.detections))
            detections = list(res.detections)
            feeds = ses.analog_feeds()
            summary["scanned"] = True
            summary["scan_seconds"] = round(ses.scan_seconds, 2)
            if args.scans > 1:
                summary["all_scans"] = [{"seconds": round(sec, 2), "detections": d} for sec, d in stats]
            # The scan results are on disk before any decoding starts, so a
            # failure while viewing cannot lose them.
            save_json()
            render_spectrum_png(res.spectrum, detections, os.path.join(args.out, "spectrum.png"),
                                title="FPV band sweep")

        for det in feeds:
            tag = f"{det.channel or 'feed'}_{det.fc / 1e6:.0f}MHz"
            saved, t0, error = 0, time.time(), None
            try:
                ses.select(det)
                while saved < args.frames and time.time() - t0 < args.timeout:
                    for fr in ses.view_step():
                        if saved >= args.frames:
                            break
                        Image.fromarray(fr.image).save(os.path.join(frames_dir, f"{tag}_{saved:03d}.png"))
                        saved += 1
            except (OSError, RuntimeError) as exc:
                error = str(exc)
                failed = True
            st = ses.stats
            info = {"fc_mhz": round(det.fc / 1e6, 3), "channel": det.channel,
                    "standard": getattr(ses._decoder, "standard", None) or det.standard,
                    "frames_saved": saved, "buffers": st.buffers, "frames_decoded": st.frames,
                    "locked_frames": st.locked_frames, "frames_per_second": round(st.fps, 2),
                    "capture_ms": round(st.capture_ms, 1), "decode_ms": round(st.decode_ms, 1)}
            if error:
                info["error"] = error
            summary["feeds"].append(info)
            if args.freq is not None:
                if saved:
                    det.standard = info["standard"]
                    det.label = f"Analog FM video ({det.standard}), given with --freq, not scanned"
                else:      # nothing decoded: do not leave a video claim in the JSON
                    det.kind, det.standard = KIND_OTHER, None
                    det.label = "No analog video decoded at the frequency given with --freq"
            print(f"\n{tag}: saved {saved} frame(s) to {frames_dir}  "
                  f"({st.locked_frames}/{st.frames} locked, {st.fps:.1f} frames/s including PNG writes, "
                  f"capture {st.capture_ms:.0f} ms + decode {st.decode_ms:.0f} ms per buffer)")
            if error:
                print(f"  radio error while viewing: {error}", file=sys.stderr)
            save_json()
        if not feeds:
            print("\nNo analog video feed found; nothing to decode.")
        save_json()
        print(f"\nWrote {json_path}")
    finally:
        ses.close()
    if failed:
        return 1
    return 0 if (feeds and all(f["frames_saved"] > 0 for f in summary["feeds"])) else 2


def cmd_record(args) -> int:
    from .radio import save_capture
    radio, desc, _ranges, _Session = _open(args)
    try:
        fs = args.fs * 1e6
        bw = (args.bw * 1e6) if args.bw else 0.9 * fs
        for k in range(args.count):
            cap = radio.capture(args.freq * 1e6, fs, bw, args.samples, gain=args.gain, fresh=(k == 0))
            path = f"{args.out}_{k}" if args.count > 1 else args.out
            save_capture(cap, path)
            print(f"{path}: {len(cap.iq)} samples at {cap.fs / 1e6:.2f} MSPS, gain {cap.gain:.0f} dB"
                  f"{', CLIPPED' if cap.clipped else ''}")
    finally:
        radio.close()
    return 0


def cmd_gui(args) -> int:
    from .gui import main as gui_main
    return gui_main(args)


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv = ["gui", *argv]
    args = ap.parse_args(argv)
    handler = {"gui": cmd_gui, "run": cmd_run, "scan": cmd_scan, "record": cmd_record}[args.cmd]
    try:
        return handler(args)
    except CliError as exc:
        print(f"fpvscan: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as exc:      # the radio failed in the middle of the work
        print(f"fpvscan: radio error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
