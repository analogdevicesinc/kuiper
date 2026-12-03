#!/usr/bin/env python3
"""Step 4a: rough sweep to see what is on the air.

Usage: 02_rough_sweep.py [--uri ip:192.168.2.1] [--band 5.8G] [--band 2.4G] [--gain 40]

Prints the wide continuous signals (candidates for analog video), with the
nearest FPV channel, and the regions that are only bursty (Wi-Fi and the like).
A new buffer is created for every hop; without that the frequency labels lag
by a hop or more (see troubleshooting.md, 'Signal shows up at the wrong frequency').
Strong signals also appear as weaker ghosts in neighbouring hops: a candidate
is real only if 03_capture.py still finds it when tuned onto it.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from _pluto import DEFAULT_URI, SCAN_RANGES, Pluto, nearest_channel, to_complex

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--uri", default=DEFAULT_URI)
ap.add_argument("--band", action="append", choices=list(SCAN_RANGES), help="repeatable; default 5.8G")
ap.add_argument("--gain", type=float, default=40.0)
args = ap.parse_args()

FS, BW, N, STEP, NFFT = 61.44e6, 56e6, 1 << 18, 40e6, 4096
r = Pluto(args.uri)
win = np.hanning(NFFT).astype(np.float32)
freqs, mean_p, med_p = [], [], []
t0 = time.perf_counter()
clipped_hops = 0
for band in (args.band or ["5.8G"]):
    lo, hi = SCAN_RANGES[band]
    fc = lo + STEP / 2
    while fc - STEP / 2 < hi:
        r.tune(fc, FS, BW, gain=args.gain)
        raw = r.grab(N)
        clipped_hops += int(np.abs(raw).max() >= 2040)
        z = to_complex(raw)
        seg = z[: (len(z) // NFFT) * NFFT].reshape(-1, NFFT) * win
        p = np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2
        f = fc + np.fft.fftshift(np.fft.fftfreq(NFFT, 1 / FS))
        keep = (np.abs(f - fc) <= STEP / 2) & (np.abs(f - fc) > 0.3e6)     # drop hop edges and the LO spike
        freqs.append(f[keep])
        mean_p.append(p.mean(axis=0)[keep])
        med_p.append(np.median(p, axis=0)[keep])
        fc += STEP
print(f"swept {', '.join(args.band or ['5.8G'])} in {time.perf_counter() - t0:.1f} s at gain {args.gain:.0f} dB"
      + (f"; {clipped_hops} hop(s) clipped: rerun with a lower --gain" if clipped_hops else ""))

f = np.concatenate(freqs)
order = np.argsort(f)
f, mean_p, med_p = f[order], np.concatenate(mean_p)[order], np.concatenate(med_p)[order]
mhz = np.floor(f / 1e6).astype(int)
bins = np.unique(mhz)
mean_db = np.array([10 * np.log10(mean_p[mhz == b].mean()) for b in bins])
med_db = np.array([10 * np.log10(med_p[mhz == b].mean()) for b in bins])
floor = float(np.median(med_db))


def groups(sel):
    out = []
    for b in bins[sel]:
        if out and b - out[-1][-1] <= 2:
            out[-1].append(b)
        else:
            out.append([b])
    return out


wide, narrow = [], 0
for g in groups(med_db > floor + 8):
    sel = (bins >= g[0]) & (bins <= g[-1])
    width = g[-1] - g[0] + 1
    if width < 3:
        narrow += 1
        continue
    w = 10 ** (med_db[sel] / 10)
    centre = float(np.sum(bins[sel] * w) / np.sum(w)) + 0.5
    wide.append((float(med_db[sel].max() - floor), centre, width))
print(f"noise floor reference: {floor:.1f} dB")
print("Wide continuous signals (strongest first):")
if not wide:
    print("  none. Is the transmitter on? Try another --band, or a higher --gain.")
for excess, centre, width in sorted(wide, reverse=True):
    name, nominal = nearest_channel(centre * 1e6)
    chan = f"  nearest FPV channel {name} ({nominal} MHz)" if name else ""
    print(f"  about {centre:7.1f} MHz, {width:3d} MHz wide, {excess:4.1f} dB over the floor{chan}")
print(f"Narrow continuous carriers (under 3 MHz): {narrow}")
bursty = groups((mean_db > floor + 8) & (med_db <= floor + 8))
print("Bursty only (on part of the time): " +
      (", ".join(f"{g[0]}-{g[-1] + 1} MHz" for g in bursty if g[-1] - g[0] >= 2) or "none"))
if wide:
    excess, centre, width = sorted(wide, reverse=True)[0]
    name, nominal = nearest_channel(centre * 1e6)
    target = nominal if name else round(centre)
    print(f"RESULT: strongest wide continuous signal near {centre:.1f} MHz"
          + (f" (channel {name})" if name else "") + f". Next: 03_capture.py --freq {target:.0f}")
else:
    print("RESULT: no wide continuous signal found in the swept range")
    sys.exit(1)
