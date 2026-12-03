#!/usr/bin/env python3
"""Step 8: live picture rate of the viewing pipeline in each mode (no files written).

Run from the project root, after the 'app' stage is installed:

    python <skill>/scripts/bringup/07_fps.py --freq 5732 [--standard NTSC] [--seconds 3]

Pass --standard: without it the bursts are sized for PAL, the longer of the two,
and an NTSC feed shows a lower rate than it can reach. On the development setup
(USB 2.0, 32 MB/s, NTSC): quality 11, balanced 16, fast 21 pictures/s, all locked.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.getcwd())
try:
    from fpvscan.session import Session, open_radio
    from fpvscan.types import KIND_ANALOG, Detection
except ImportError as exc:
    sys.exit(f"cannot import the project ({exc}). Run from the project root, inside the virtual environment.")

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--freq", type=float, required=True, help="MHz of the feed")
ap.add_argument("--standard", choices=["NTSC", "PAL"], default=None)
ap.add_argument("--uri", default=None)
ap.add_argument("--sim", action="store_true", help="simulated scene instead of hardware")
ap.add_argument("--seconds", type=float, default=3.0)
args = ap.parse_args()

radio, desc = open_radio(uri=args.uri, sim=args.sim)
print(desc)
ok = True
for mode in ("quality", "balanced", "fast"):
    ses = Session(radio, mode=mode)
    ses.select(Detection(fc=args.freq * 1e6, bw=0.0, power_db=0.0, snr_db=0.0, kind=KIND_ANALOG,
                         standard=args.standard))
    for _ in range(3):
        ses.view_step()                      # warm up: auto gain, buffer creation, standard detection
    t0 = time.perf_counter()
    pictures = bursts = locked = 0
    while time.perf_counter() - t0 < args.seconds:
        frames = ses.view_step()
        bursts += 1
        pictures += len(frames)
        locked += sum(f.locked for f in frames)
    dt = time.perf_counter() - t0
    cap = ses._cap
    print(f"{mode:9s} {cap['fs'] / 1e6:5.1f} MSPS, {cap['n'] / cap['fs'] * 1e3:4.1f} ms bursts: "
          f"{pictures / dt:5.1f} pictures/s, locked {locked}/{pictures}, "
          f"capture {ses.stats.capture_ms:.0f} ms, decode {ses.stats.decode_ms:.0f} ms")
    ok &= pictures > 0 and locked >= 0.9 * pictures
    ses._drain()
radio.close()
print("RESULT:", "PASS" if ok else "FAIL: pictures missing or not locked (see troubleshooting.md, 'Picture')")
sys.exit(0 if ok else 1)
