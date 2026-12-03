#!/usr/bin/env python3
"""Step 4b: tune onto a candidate, choose the gain, record a burst of raw IQ.

Usage: 03_capture.py --freq 5732 [--uri ip:192.168.2.1] [--fs 20] [--out recordings/first_look]

Writes <out>.npy (int16, shape [N,2] = I,Q) and <out>.json (metadata), the same
format the project's `fpvscan.radio.load_capture` reads.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from _pluto import DEFAULT_URI, Pluto, pick_gain, to_complex

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--uri", default=DEFAULT_URI)
ap.add_argument("--freq", type=float, required=True, help="MHz")
ap.add_argument("--fs", type=float, default=20.0, help="MSPS (default 20)")
ap.add_argument("--bw", type=float, default=None, help="RF bandwidth in MHz (default 0.9 x fs)")
ap.add_argument("--samples", type=int, default=1 << 22, help="default 4194304 (210 ms at 20 MSPS)")
ap.add_argument("--gain", type=float, default=None, help="dB; default: chosen from a gain sweep")
ap.add_argument("--out", default="recordings/first_look")
args = ap.parse_args()

fs = args.fs * 1e6
bw = (args.bw * 1e6) if args.bw else 0.9 * fs
r = Pluto(args.uri)
r.tune(args.freq * 1e6, fs, bw)
if args.gain is None:
    print("gain sweep:")
    gain = pick_gain(r)
else:
    gain = args.gain
gain = r.set_gain(gain)
time.sleep(0.05)
raw = r.grab(args.samples)
z = to_complex(raw)
env = np.abs(z)
clipped = bool(np.abs(raw).max() >= 2040)

base = args.out[:-4] if args.out.endswith(".npy") else args.out
os.makedirs(os.path.dirname(os.path.abspath(base)) or ".", exist_ok=True)
np.save(base + ".npy", raw)
with open(base + ".json", "w") as fh:
    json.dump({"fc": args.freq * 1e6, "fs": r.fs, "bw": bw, "gain": gain, "n": len(raw), "t": time.time(),
               "clipped": clipped, "dtype": "int16, shape [N,2] = I,Q"}, fh)

nfft = 2048
seg = z[: (len(z) // nfft) * nfft].reshape(-1, nfft) * np.hanning(nfft)
p = (np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2).mean(axis=0)
f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / r.fs))
p_sig = np.clip(p - np.percentile(p, 10), 0, None)
cum = np.cumsum(p_sig) / max(p_sig.sum(), 1e-30)
lo, hi = f[np.searchsorted(cum, 0.005)], f[min(np.searchsorted(cum, 0.995), nfft - 1)]
cv = float(env.std() / max(env.mean(), 1e-9))
print(f"saved {base}.npy/.json: {len(raw)} samples = {len(raw) / r.fs * 1e3:.0f} ms at {r.fs / 1e6:.2f} MSPS, gain {gain:.0f} dB"
      f"{', CLIPPED (lower the gain)' if clipped else ''}")
print(f"amplitude: mean {env.mean():.0f} counts of 2047, envelope std/mean {cv:.2f} "
      f"({'constant envelope, as FM is' if cv < 0.3 else 'not constant: noise, OFDM, or strong multipath'})")
print(f"occupied band (99% of the power above the floor): {lo / 1e6:+.1f} .. {hi / 1e6:+.1f} MHz around the centre")
print(f"RESULT: recorded {base}" + (" (CLIPPED)" if clipped else "") + f". Next: 04_analyse.py {base}")
