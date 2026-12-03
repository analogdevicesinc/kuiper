#!/usr/bin/env python3
"""Watch the live picture's colour for a while and catch pictures whose hue jumps.

Run from the project root, after the 'app' stage is installed:

    python <skill>/scripts/bringup/09_colour_watch.py --freq 5732 --standard NTSC [--seconds 60]

For every decoded picture the mean hue of its saturated pixels is measured. A
steady scene gives a steady hue; a picture whose hue is far from the median is
saved together with the raw burst it was decoded from (out/colour/), so the
cause can be examined offline instead of guessed.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.getcwd())
import numpy as np

try:
    from PIL import Image

    from fpvscan.radio import save_capture
    from fpvscan.session import Session, open_radio
    from fpvscan.types import KIND_ANALOG, Detection
except ImportError as exc:
    sys.exit(f"cannot import the project ({exc}). Run from the project root, inside the virtual environment.")

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--freq", type=float, required=True, help="MHz of the feed")
ap.add_argument("--standard", choices=["NTSC", "PAL"], default=None)
ap.add_argument("--mode", default="quality", choices=["quality", "balanced", "fast"])
ap.add_argument("--seconds", type=float, default=60.0)
ap.add_argument("--threshold", type=float, default=15.0, help="degrees from the median hue that count as a jump")
ap.add_argument("--uri", default=None)
ap.add_argument("--sim", action="store_true")
ap.add_argument("--out", default="out/colour")
args = ap.parse_args()


def hue_of(image: np.ndarray):
    a = image.astype(np.float32)
    y = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    u, v = a[..., 2] - y, a[..., 0] - y
    sel = np.hypot(u, v) > 25.0
    if sel.mean() < 0.02:
        return None, float(sel.mean())
    return float(np.degrees(np.arctan2(v[sel].sum(), u[sel].sum()))), float(sel.mean())


radio, desc = open_radio(uri=args.uri, sim=args.sim)
print(desc)
ses = Session(radio, mode=args.mode)
ses.select(Detection(fc=args.freq * 1e6, bw=0.0, power_db=0.0, snr_db=0.0, kind=KIND_ANALOG, standard=args.standard))
rows = []          # (time, hue, saturated fraction, envelope_cv, distorted, colour, locked)
kept = []          # (frame image, capture) of recent pictures, to save the ones that jump
t0 = time.time()
while time.time() - t0 < args.seconds:
    for fr in ses.view_step():
        hue, frac = hue_of(fr.image)
        d = fr.details
        rows.append((time.time() - t0, hue, frac, float(d.get("envelope_cv", np.nan)),
                     bool(d.get("distorted", False)), bool(fr.colour), bool(fr.locked)))
        kept.append((fr.image, ses.last_capture))
        if len(kept) > 400:
            kept.pop(0)
ses.close()

hues = np.array([r[1] for r in rows if r[1] is not None and r[5]], dtype=float)
if len(hues) < 10:
    sys.exit(f"only {len(hues)} colour pictures with enough saturated area; nothing to compare")
# circular median via the mean direction of the central half
ref = np.degrees(np.arctan2(np.sin(np.radians(hues)).mean(), np.cos(np.radians(hues)).mean()))
dev_all = (hues - ref + 180.0) % 360.0 - 180.0
ref = ref + float(np.median(dev_all))
os.makedirs(args.out, exist_ok=True)
jumps = []
offset = len(rows) - len(kept)
for i, r in enumerate(rows):
    if r[1] is None or not r[5]:
        continue
    dev = (r[1] - ref + 180.0) % 360.0 - 180.0
    if abs(dev) > args.threshold:
        jumps.append((i, dev, r))
        if i >= offset and len(jumps) <= 6:
            img, cap = kept[i - offset]
            base = os.path.join(args.out, f"jump_{i:05d}")
            Image.fromarray(img).save(base + ".png")
            if cap is not None:
                save_capture(cap, base)
dev = (hues - ref + 180.0) % 360.0 - 180.0
colour = sum(1 for r in rows if r[5])
print(f"{len(rows)} pictures in {args.seconds:.0f} s ({colour} colour, {len(rows) - colour} monochrome, "
      f"{sum(1 for r in rows if not r[6])} not locked)")
print(f"hue of the saturated areas: median {ref:.1f} deg, spread 5%..95% {np.percentile(dev, 5):+.1f}..{np.percentile(dev, 95):+.1f} deg, "
      f"extremes {dev.min():+.1f}..{dev.max():+.1f} deg")
ecv = np.array([r[3] for r in rows])
print(f"envelope std/mean: median {np.nanmedian(ecv):.2f}, max {np.nanmax(ecv):.2f}; flagged distorted: {sum(r[4] for r in rows)}")
# Timeline: do the jumps cluster (start-up, someone moving) or are they spread out?
step = max(args.seconds / 12.0, 1.0)
jump_idx = {i for i, _, _ in jumps}
print(f"timeline ({step:.1f} s bins): pictures / hue jumps / monochrome / median envelope std/mean")
for b in range(int(np.ceil(args.seconds / step))):
    sel = [(i, r) for i, r in enumerate(rows) if b * step <= r[0] < (b + 1) * step]
    if not sel:
        continue
    e = np.nanmedian([r[3] for _, r in sel])
    print(f"  {b * step:5.1f} s: {len(sel):4d} / {sum(i in jump_idx for i, _ in sel):3d} / "
          f"{sum(not r[5] for _, r in sel):3d} / {e:.2f}")
for i, d, r in jumps[:6]:
    print(f"  picture {i} at {r[0]:5.1f} s: hue {d:+.1f} deg from the median, envelope std/mean {r[3]:.2f}, distorted={r[4]}")
if jumps:
    print(f"RESULT: {len(jumps)} of {colour} colour pictures jumped by more than {args.threshold:.0f} deg; "
          f"saved to {args.out}/ (PNG and raw burst). See troubleshooting.md, 'Picture'.")
    sys.exit(1)
print(f"RESULT: PASS: hue steady within {args.threshold:.0f} deg over {colour} colour pictures")
