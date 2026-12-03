#!/usr/bin/env python3
"""Step 5: exercise the project's radio layer and record a dataset for offline work.

Run from the project root, after the 'foundation' stage is installed:

    python <skill>/scripts/bringup/06_record_dataset.py --freq 5732 [--other 2437 --other 5200]

Records, under recordings/ (git-ignored):
  video_20M_auto        210 ms of the feed at 20 MSPS, auto gain (the main development recording)
  stream_20M_0..7       eight consecutive 39 ms bursts, exactly as the live viewer receives them
  video_offs_20M        the feed 5 MHz off-centre
  video_wide_61M44      the feed 13 MHz off-centre in a sweep-style 61.44 MSPS capture
  noise_20M, noise_61M44   an empty frequency (--quiet)
  other_<MHz>_20M       anything given with --other (Wi-Fi, Bluetooth, ...) as non-video examples

Record early: the transmitter may not stay on, and a demodulator is much faster
to develop against a recording than against live hardware.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.getcwd())
import numpy as np

try:
    from fpvscan.probe import probe_video
    from fpvscan.radio import PlutoSource, save_capture
except ImportError as exc:
    sys.exit(f"cannot import the project ({exc}). Run this from the project root after "
             f"'install_stage.sh foundation', inside the virtual environment.")

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--freq", type=float, required=True, help="MHz of the video feed found in step 4")
ap.add_argument("--uri", default=None, help="default ip:192.168.2.1")
ap.add_argument("--quiet", type=float, default=None, help="MHz of an empty frequency (default: feed + 170 MHz)")
ap.add_argument("--other", type=float, action="append", default=[], help="MHz of a non-video signal (repeatable)")
ap.add_argument("--out", default="recordings")
args = ap.parse_args()

radio = PlutoSource(args.uri, verbose=True) if args.uri else PlutoSource(verbose=True)
print(f"control over {radio.uri}, streaming over {radio.stream_uri}")
fc = args.freq * 1e6
quiet = (args.quiet * 1e6) if args.quiet else fc + 170e6
if quiet > radio.limits.fc_max - 40e6:
    quiet = fc - 170e6
results = {}


def rec(name, f, fs, bw, n, fresh=True):
    t0 = time.perf_counter()
    cap = radio.capture(f, fs, bw, n, gain=None, fresh=fresh)
    dt = time.perf_counter() - t0
    save_capture(cap, os.path.join(args.out, name))
    p = probe_video(cap)
    results[name] = p
    print(f"{name:20s} {cap.fc / 1e6:7.1f} MHz {cap.fs / 1e6:5.2f} MSPS gain {cap.gain:2.0f} dB "
          f"{'CLIPPED ' if cap.clipped else ''}mean |z| {np.abs(cap.iq).mean():6.1f} in {dt * 1e3:4.0f} ms -> "
          f"video={p.is_video} {p.standard or '-'} score {p.score:.2f} line {p.line_rate_hz:.0f} Hz", flush=True)


rec("video_20M_auto", fc, 20e6, 18e6, 1 << 22)
for k in range(8):
    rec(f"stream_20M_{k}", fc, 20e6, 18e6, 3 << 18, fresh=False)
rec("video_offs_20M", fc + 5e6, 20e6, 18e6, 1 << 20)
rec("video_wide_61M44", fc + 13e6, 61.44e6, 56e6, 1 << 21)
rec("noise_20M", quiet, 20e6, 18e6, 1 << 20)
rec("noise_61M44", quiet, 61.44e6, 56e6, 1 << 20)
for f in args.other:
    rec(f"other_{f:.0f}_20M", f * 1e6, 20e6, 18e6, 1 << 21)
radio.close()

video_ok = results["video_20M_auto"].is_video and all(results[f"stream_20M_{k}"].is_video for k in range(8))
noise_ok = not results["noise_20M"].is_video and not results["noise_61M44"].is_video
if video_ok and noise_ok:
    print(f"RESULT: PASS. Feed is {results['video_20M_auto'].standard}; dataset in {args.out}/")
    sys.exit(0)
print("RESULT: FAIL. " + ("" if video_ok else "The feed was not recognised as video in every capture "
                           "(see troubleshooting.md, 'No line sync in a capture'). ")
      + ("" if noise_ok else "The --quiet frequency is not empty: choose another."))
sys.exit(1)
