"""Decode a recorded capture to PNG frames.

    python -m fpvscan.demod recordings/ntsc_5732_20M_auto --out out/demod

Splits long recordings into viewer-sized buffers with --chunk-ms to imitate
live operation (each buffer is decoded on its own, like a burst capture).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

from ..radio import load_capture
from ..types import Capture
from . import VideoDecoder


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fpvscan.demod", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recordings", nargs="+", help="recordings written by fpvscan.radio.save_capture (.npy/.json base name)")
    ap.add_argument("--out", default="out/demod", help="directory for the PNG frames")
    ap.add_argument("--standard", choices=["NTSC", "PAL"], default=None, help="force a standard (default: detect)")
    ap.add_argument("--mono", action="store_true", help="do not decode colour")
    ap.add_argument("--deinterlace", choices=["weave", "blend", "field"], default="weave")
    ap.add_argument("--chunk-ms", type=float, default=0.0,
                    help="split each recording into buffers of this length and decode them separately")
    ap.add_argument("--max-frames", type=int, default=0, help="stop after this many frames per recording")
    args = ap.parse_args(argv)

    from PIL import Image

    os.makedirs(args.out, exist_ok=True)
    dec = VideoDecoder(standard=args.standard, colour=not args.mono, deinterlace=args.deinterlace)
    total = 0
    for path in args.recordings:
        cap = load_capture(path)
        name = os.path.basename(path)
        for ext in (".npy", ".json"):
            if name.endswith(ext):
                name = name[: -len(ext)]
        if args.chunk_ms > 0:
            n = int(args.chunk_ms * 1e-3 * cap.fs)
            chunks = [Capture(iq=cap.iq[i:i + n], fc=cap.fc, fs=cap.fs, bw=cap.bw, gain=cap.gain, t=cap.t)
                      for i in range(0, len(cap.iq) - n + 1, n)]
        else:
            chunks = [cap]
        k = 0
        for ci, chunk in enumerate(chunks):
            t0 = time.perf_counter()
            frames = dec.decode(chunk)
            ms = 1e3 * (time.perf_counter() - t0)
            if not frames:
                print(f"{name}[{ci}]: no picture ({dec.last_info.get('reason', '')}), {ms:.1f} ms")
            for fr in frames:
                out = os.path.join(args.out, f"{name}_{k:03d}.png")
                Image.fromarray(fr.image).save(out)
                d = fr.details
                print(f"{out}: {fr.standard} {fr.image.shape[1]}x{fr.image.shape[0]} "
                      f"{'colour' if fr.colour else 'mono'} locked={fr.locked} quality={fr.quality:.2f} "
                      f"h_lock={d['h_lock']:.3f} snr={d['snr_db']:.1f} dB rows={d['rows_filled']:.2f} "
                      f"decode={ms / len(frames):.1f} ms")
                k += 1
                total += 1
                if args.max_frames and k >= args.max_frames:
                    break
            if args.max_frames and k >= args.max_frames:
                break
    print(f"{total} frame(s) written to {args.out}")
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main())
