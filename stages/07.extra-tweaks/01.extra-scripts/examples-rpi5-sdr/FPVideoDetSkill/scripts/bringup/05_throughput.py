#!/usr/bin/env python3
"""Step 3: compare the ip: and usb: backends for streaming and for retuning.

Usage: 05_throughput.py [--uri ip:192.168.2.1] [--freq 5800]

On the development Pluto: streaming was 21 MB/s over ip and 32 MB/s over usb,
while a retune plus a new small buffer took 43 ms over ip and 80 ms over usb.
That is why the application sweeps over ip and streams video over usb.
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
ap.add_argument("--freq", type=float, default=5800.0, help="MHz")
args = ap.parse_args()

first = Pluto(args.uri)
uris = [args.uri]
twin = first.usb_twin() if args.uri.startswith("ip:") else None
if twin:
    uris.append(twin)
else:
    print("no usb: twin of this Pluto found (or already on usb:); measuring one backend only")
del first

results = {}
for uri in uris:
    try:
        r = Pluto(uri)
    except SystemExit as exc:
        print(f"{uri}: {exc}")
        continue
    r.tune(args.freq * 1e6, 20e6, 18e6, gain=30)
    rates = []
    for n in (1 << 19, 3 << 18, 1 << 20):
        buf = r.iio.Buffer(r.rx, n, False)
        ts = []
        for _ in range(8):
            t0 = time.perf_counter()
            buf.refill()
            buf.read()
            ts.append(time.perf_counter() - t0)
        del buf
        med = float(np.median(ts[1:]))
        rates.append(n * 4 / med / 1e6)
        print(f"{uri:18s} n {n:8d} ({n / 20e6 * 1e3:4.1f} ms of signal): {med * 1e3:6.1f} ms per buffer "
              f"= {1 / med:4.1f} buffers/s, {n * 4 / med / 1e6:5.1f} MB/s")
    ts = []
    for k in range(6):
        t0 = time.perf_counter()
        r.rxlo.attrs["frequency"].value = str(int(args.freq * 1e6 + (k + 1) * 40e6 * (-1) ** k))
        r.grab(1 << 17)
        ts.append(time.perf_counter() - t0)
    retune = float(np.median(ts)) * 1e3
    print(f"{uri:18s} retune + new 131072-sample buffer: {retune:.0f} ms")
    results[uri] = (float(np.mean(rates)), retune)
    del r

if results:
    best_stream = max(results, key=lambda u: results[u][0])
    best_retune = min(results, key=lambda u: results[u][1])
    mbs = results[best_stream][0]
    print(f"RESULT: stream over {best_stream} ({mbs:.0f} MB/s = {mbs / 4:.1f} MSPS sustained; a 36 ms burst at "
          f"20 MSPS gives about {mbs / (0.036 * 20 * 4):.0f} pictures/s), sweep over {best_retune}")
