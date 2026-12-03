#!/usr/bin/env python3
"""Step 11: repeated live scans (quick version). Counts how often the feed is found
and how often anything else is reported as analog video, and prints the mean and
slowest scan time.

Run from the project root, after the 'app' stage is installed:

    python <skill>/scripts/bringup/08_soak.py [--scans 10] [--band 5.8G] [--expect 5732]

By default this is 10 scans of the 5.8 GHz band only (about 3 s per scan, so about
30 s). For the full soak of the FPVideoDetection skill, pass
--scans 60 --band 5.8G --band 2.4G --band 1.2G (about 4 s per scan): that also looks
for false video reports in every band the application sweeps.

Pass rule: no other analog-video report at all, and at most max(1, 5 % of the scans)
misses. A 95 % rule alone would fail 10 scans on a single fade.

The expected feeds default to every analog feed the first scan reports (give
--expect to name one). When a scan misses one, the captures the classifier
judged during that scan and a burst taken right after are saved
(recordings/miss_*) so
the cause can be examined: without samples from that moment it cannot be.
On the development setup: 208 of 210 scans found the feed, none reported false video.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.getcwd())
import numpy as np

try:
    from fpvscan.probe import probe_video
    from fpvscan.radio import save_capture
    from fpvscan.session import Session, open_radio, parse_ranges
    from fpvscan.types import KIND_ANALOG
except ImportError as exc:
    sys.exit(f"cannot import the project ({exc}). Run from the project root, inside the virtual environment.")

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--scans", type=int, default=10)
ap.add_argument("--band", action="append", help="5.8G, 2.4G, 1.2G (repeatable; default 5.8G only)")
ap.add_argument("--expect", type=float, default=None, help="MHz of the feed that must be found")
ap.add_argument("--uri", default=None)
ap.add_argument("--sim", action="store_true")
args = ap.parse_args()
if not args.band:
    args.band = ["5.8G"]

class Judged:
    """Passes captures through and remembers the ones taken on a feed during the
    current scan: those are what the classifier actually judged. The capture
    taken after a miss often looks fine, because a fade lasts a fraction of a second."""

    def __init__(self, radio):
        self._radio, self.limits, self.kept, self.targets = radio, radio.limits, [], None

    def capture(self, fc, fs, bw, n, gain=None, fresh=True):
        cap = self._radio.capture(fc, fs, bw, n, gain=gain, fresh=fresh)
        near = self.targets is None or any(abs(cap.fc - f) < 5e6 for f in self.targets)
        if near and cap.fs < 40e6 and len(self.kept) < 12:
            self.kept.append(cap)
        return cap

    def close(self):
        self._radio.close()

    def __getattr__(self, name):
        return getattr(self._radio, name)


radio, desc = open_radio(uri=args.uri, sim=args.sim)
radio = Judged(radio)
ses = Session(radio, parse_ranges(args.band))
print(desc)
expect = [args.expect * 1e6] if args.expect else None
radio.targets = expect
found = missed = false_video = absent_scans = 0
t_start = time.time()
scan_s = []
for i in range(args.scans):
    radio.kept = []
    t_scan = time.perf_counter()
    res = ses.scan()
    scan_s.append(time.perf_counter() - t_scan)
    analog = [d for d in res.detections if d.kind == KIND_ANALOG]
    if expect is None:
        if not analog:
            sys.exit("the first scan found no analog feed; pass --expect MHZ or check the transmitter")
        expect = [d.fc for d in analog]
        radio.targets = expect
        print("expecting analog video at " + ", ".join(f"{f / 1e6:.1f} MHz" for f in expect), flush=True)
    missing = [f for f in expect if not any(abs(d.fc - f) < 1.5e6 for d in analog)]
    good = not missing
    extra = [d for d in analog if not any(abs(d.fc - f) < 1.5e6 for f in expect)]
    false_video += len(extra)
    for d in extra:
        print(f"scan {i + 1}: analog video also reported at {d.fc / 1e6:.1f} MHz ({d.label}). "
              f"A second transmitter, or a false report?", flush=True)
    if good:
        found += 1
        if (i + 1) % 5 == 0:
            print(f"  {i + 1}/{args.scans} scans, feed found {found}, missed {missed} "
                  f"({time.time() - t_start:.0f} s)", flush=True)
        continue
    missed += 1
    target = missing[0]
    near_dets = [d for d in res.detections if abs(d.fc - target) < 6e6]
    near = [(round(d.fc / 1e6, 1), d.label) for d in near_dets]
    for d in near_dets:          # the classifier's own evidence for what it saw there
        print(f"scan {i + 1}: at {d.fc / 1e6:.1f} MHz duty {d.duty_cycle:.2f}, snr {d.snr_db:.0f} dB, "
              f"evidence {d.to_json()['details']}", flush=True)
    judged = [c for c in radio.kept if abs(c.fc - target) < 5e6]
    stamp = int(time.time())
    for k, c in enumerate(judged):
        save_capture(c, os.path.join("recordings", f"miss_{stamp}_judged{k}"))
    cap = radio.capture(target, 20e6, 18e6, 1 << 20)
    name = os.path.join("recordings", f"miss_{stamp}")
    save_capture(cap, name)
    p = probe_video(cap, max_samples=len(cap.iq))
    level = float(np.abs(cap.iq).mean())
    # Noise has a Rayleigh envelope (std/mean 0.52); a carrier, modulated or not, is far steadier.
    absent = (not p.is_video) and p.envelope_cv > 0.45 and not near
    absent_scans += int(absent)
    verdict = ("NO CARRIER there: the transmitter is off, restarting or on another channel" if absent
               else "a carrier is there but without video sync: fade, multipath or an interrupted camera")
    print(f"scan {i + 1} MISSED the feed at {target / 1e6:.1f} MHz; nearby detections {near}; "
          f"{len(judged)} capture(s) the classifier judged saved as {name}_judged*; capture taken right after saved to {name}: "
          f"gain {cap.gain:.0f} dB, mean amplitude {level:.0f} counts, envelope std/mean {p.envelope_cv:.2f}, "
          f"sync score {p.score:.2f} -> {verdict}", flush=True)
ses.close()
print(f"{args.scans} scans in {time.time() - t_start:.0f} s: every expected feed found in {found}, missed in {missed}, "
      f"other analog-video reports {false_video}")
print(f"bands {'+'.join(args.band)}: scan time mean {sum(scan_s) / len(scan_s):.2f} s, slowest {max(scan_s):.2f} s")
allowed = max(1, int(0.05 * args.scans))
ok = false_video == 0 and missed <= allowed
if ok:
    print("RESULT: PASS")
elif false_video == 0 and absent_scans == missed:
    print(f"RESULT: FAIL, but each of the {missed} misses had no carrier at the expected frequency: the transmitter "
          f"was off the air, which is not a scanner fault. Check the feed with 07_fps.py and run the soak again.")
else:
    print("RESULT: FAIL: see troubleshooting.md, 'Scan misses the feed' / 'False video reports'")
sys.exit(0 if ok else 1)
