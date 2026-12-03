#!/usr/bin/env python3
"""Step 3: can the Pluto deliver contiguous bursts at high sample rates, and how fast?

Usage: 01_burst_timing.py [--uri ip:192.168.2.1] [--freq 5800]

What to expect on USB 2.0: every capture returns the full sample count, and the
transfer rate is around 20 MB/s (ip) or 30 MB/s (usb), far below the 80 MB/s that
continuous 20 MSPS would need. That gap is why the application works in bursts.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from _pluto import DEFAULT_URI, Pluto

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--uri", default=DEFAULT_URI)
ap.add_argument("--freq", type=float, default=5800.0, help="MHz to tune to (any frequency will do)")
args = ap.parse_args()

r = Pluto(args.uri)
print(f"{r.uri}: {r.model}, firmware {r.ctx.attrs.get('fw_version', '?')}")
ok = True
for fs, n in ((20e6, 1 << 20), (30.72e6, 1 << 21), (61.44e6, 1 << 22)):
    try:
        r.tune(args.freq * 1e6, fs, 0.9 * min(fs, 62e6), gain=30)
        buf = r.iio.Buffer(r.rx, n, False)
        times, size = [], 0
        for _ in range(5):
            t0 = time.perf_counter()
            buf.refill()
            raw = buf.read()
            times.append(time.perf_counter() - t0)
            size = len(raw) // 4
        del buf
        med = float(np.median(times[1:]))
        good = size == n
        ok &= good
        print(f"fs {r.fs / 1e6:6.2f} MSPS  n {n:8d} ({n / r.fs * 1e3:5.1f} ms of signal)  "
              f"transfer {med * 1e3:5.0f} ms = {n * 4 / med / 1e6:5.1f} MB/s  "
              f"{'ok' if good else f'SHORT: {size} samples'}")
    except Exception as exc:
        ok = False
        print(f"fs {fs / 1e6:6.2f} MSPS  n {n:8d}  FAILED: {type(exc).__name__}: {exc}")
print("RESULT:", "PASS: full-length bursts at every rate" if ok else "FAIL: see troubleshooting.md, 'Short or failed captures'")
sys.exit(0 if ok else 1)
