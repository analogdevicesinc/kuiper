#!/usr/bin/env python3
"""Step 4c: is a recording analog FM video, and which standard?

Usage: 04_analyse.py recordings/first_look

FM-demodulates the recording and looks for what only composite video has:
a baseband that repeats at the line rate (15734 Hz NTSC, 15625 Hz PAL) and at
the frame rate, a sync-tip level sitting at one extreme about 7 % of the time,
a colour subcarrier (3.58 MHz NTSC, 4.43 MHz PAL) and audio subcarriers.
Needs NumPy only.
"""
import json
import sys

import numpy as np

if len(sys.argv) != 2:
    sys.exit(__doc__)
base = sys.argv[1]
base = base[:-4] if base.endswith(".npy") else (base[:-5] if base.endswith(".json") else base)
meta = json.load(open(base + ".json"))
fs = float(meta["fs"])
raw = np.load(base + ".npy")
z = np.ascontiguousarray(raw, dtype=np.int16).reshape(-1).astype(np.float32).view(np.complex64)
z = z - z.mean()
d = np.angle(z[1:] * np.conj(z[:-1])) * (fs / (2 * np.pi))          # instantaneous frequency, Hz
print(f"{base}: {len(z)} samples at {fs / 1e6:.3f} MSPS, centre {meta['fc'] / 1e6:.1f} MHz, gain {meta.get('gain', '?')} dB")
print(f"instantaneous frequency: 1% {np.percentile(d, 1) / 1e6:+.2f}  median {np.median(d) / 1e6:+.2f}  "
      f"99% {np.percentile(d, 99) / 1e6:+.2f} MHz")

# Luminance band only, decimated, then autocorrelation.
dec = max(int(fs // 2.5e6), 1)
k = np.arange(-8 * dec, 8 * dec + 1)
taps = np.sinc(k / dec) * np.hanning(len(k))
taps /= taps.sum()
v = np.convolve(d, taps, mode="same")[::dec]
fsd = fs / dec
v = np.clip(v, *np.percentile(v, [0.5, 99.5]))
v = v - v.mean()
nfft = 1 << int(np.ceil(np.log2(2 * len(v))))
ac = np.fft.irfft(np.abs(np.fft.rfft(v, nfft)) ** 2)[: len(v) // 2]
ac /= ac[0]


def peak(centre, half):
    a, b = max(int(centre - half), 1), min(int(centre + half) + 2, len(ac) - 1)
    i = a + int(np.argmax(ac[a:b]))
    y0, y1, y2 = ac[i - 1], ac[i], ac[i + 1]
    den = y0 - 2 * y1 + y2
    return i + (0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0), float(y1)


t_mid = 0.5 * (1 / 15734.264 + 1 / 15625.0) * fsd
lag, score = peak(t_mid, 0.015 * t_mid)
period, m = lag, 2
while m * period * 1.01 + 2 < len(ac) and m <= 64:
    lag_m, s_m = peak(m * period, max(1.5, 0.004 * m * period))
    if s_m < 0.5 * score:
        break
    period, m = lag_m / m, m * 2
line_rate = fsd / period
std = "NTSC" if abs(line_rate - 15734.264) < abs(line_rate - 15625.0) else "PAL"
nominal = 15734.264 if std == "NTSC" else 15625.0
print(f"line-rate periodicity: {score:.2f} (video is typically above 0.7, noise and Wi-Fi near 0), "
      f"line rate {line_rate:.1f} Hz")
for name, t in (("NTSC frame 33.37 ms", 33.3667e-3), ("PAL frame 40.00 ms", 40e-3)):
    j = int(round(t * fsd))
    if j + 50 < len(ac):
        print(f"  correlation one {name} later: {ac[j - 40:j + 40].max():.2f}")

# Level clusters: where the demodulated signal spends its time.
hist, edges = np.histogram(d[:: max(len(d) // 2_000_000, 1)], bins=60)
frac = hist / hist.sum()
lo_tail = float(np.percentile(d, 3.5))       # middle of a sync tip that occupies ~7.5 % of the time
hi_tail = float(np.percentile(d, 96.5))
med = float(np.median(d))
polarity = 1 if (med - lo_tail) > (hi_tail - med) * 0.6 else -1
print(f"levels: lowest cluster near {lo_tail / 1e6:+.2f} MHz, median {med / 1e6:+.2f}, top near {hi_tail / 1e6:+.2f} MHz")

# Subcarriers in the demodulated baseband.
nf = 8192
seg = d[: (len(d) // nf) * nf].reshape(-1, nf) * np.hanning(nf)
P = 10 * np.log10((np.abs(np.fft.rfft(seg, axis=1)) ** 2).mean(axis=0) + 1e-30)
F = np.fft.rfftfreq(nf, 1 / fs)
found = []
for label, f0 in (("NTSC colour 3.58 MHz", 3.579545e6), ("PAL colour 4.43 MHz", 4.43361875e6),
                  ("audio 6.0 MHz", 6.0e6), ("audio 6.5 MHz", 6.5e6)):
    if f0 > 0.47 * fs:
        continue
    near = np.abs(F - f0) < 30e3
    ref = (np.abs(F - f0) > 150e3) & (np.abs(F - f0) < 500e3)
    excess = float(P[near].max() - np.median(P[ref]))
    if excess > 8:
        found.append(f"{label} (+{excess:.0f} dB)")
print("subcarriers: " + (", ".join(found) if found else "none found"))

if score >= 0.35 and abs(line_rate - nominal) / nominal < 0.003:
    print(f"RESULT: analog FM video, {std}. Sync tips at the {'lowest' if polarity > 0 else 'highest'} "
          f"instantaneous frequency (polarity {polarity:+d}).")
    sys.exit(0)
print("RESULT: no line sync found. Not analog video, off frequency, or too weak. "
      "See troubleshooting.md, 'No line sync in a capture'.")
sys.exit(1)
