"""Command line for the synthetic signal generator.

    python -m fpvscan.synth patterns --out out/synth/patterns
    python -m fpvscan.synth capture  --out recordings/synth_pal --standard PAL --snr 25
    python -m fpvscan.synth capture  --out recordings/sim_r3 --scene --fc 5732 --fs 20 -n 786432
    python -m fpvscan.synth scene
    python -m fpvscan.synth bench
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import numpy as np


def _cmd_patterns(args) -> int:
    from PIL import Image
    from . import PATTERNS, pattern_image
    os.makedirs(args.out, exist_ok=True)
    standards = ("NTSC", "PAL") if args.standard == "both" else (args.standard,)
    for std in standards:
        for name in PATTERNS:
            path = os.path.join(args.out, f"{name}_{std}.png")
            Image.fromarray(pattern_image(name, std, args.frame)).save(path)
            print(path)
    return 0


def _cmd_capture(args) -> int:
    from ..radio import save_capture
    from . import SimRadio, make_video_capture
    fs = args.fs * 1e6
    n = args.n if args.n else int(round(args.duration * fs))
    if args.scene:
        radio = SimRadio(seed=args.seed)
        gain = None if args.gain is None else float(args.gain)
        bw = (args.bw * 1e6) if args.bw else 0.9 * fs
        cap = radio.capture(args.fc * 1e6, fs, bw, n, gain=gain)
    else:
        pattern = args.image if args.image else args.pattern
        cap = make_video_capture(
            args.standard, pattern, fs=fs, n=n, snr_db=args.snr, amplitude=args.amplitude,
            t0=args.t0, clock_ppm=args.ppm, carrier_offset_hz=args.offset * 1e3,
            polarity=-1 if args.invert else 1, deviation_hz=args.deviation * 1e6,
            audio_hz=None if args.audio <= 0 else args.audio * 1e6,
            preemphasis=args.preemphasis, colour=not args.mono, multipath_amp=args.multipath,
            quantise=True, fc=args.fc * 1e6, seed=args.seed)
    save_capture(cap, args.out)
    base = args.out[:-4] if args.out.endswith(".npy") else args.out
    print(f"wrote {base}.npy / .json: {len(cap.iq)} samples, fc={cap.fc / 1e6:.3f} MHz, "
          f"fs={cap.fs / 1e6:.3f} MSPS, gain={cap.gain:.0f} dB, clipped={cap.clipped}")
    return 0


def _cmd_scene(args) -> int:
    from . import default_scene
    print(f"{'name':24s} {'fc MHz':>9s} {'bw MHz':>7s} {'dBm':>6s}  kind / standard")
    for e in default_scene():
        t = e.truth()
        print(f"{t['name']:24s} {t['fc'] / 1e6:9.1f} {t['bw'] / 1e6:7.1f} {t['power_dbm']:6.0f}  "
              f"{t['kind']}{' / ' + t['standard'] if t['standard'] else ''}")
    return 0


def _cmd_bench(args) -> int:
    from . import SimRadio

    def run(label, fn, rep=8):
        ts = []
        for _ in range(rep):
            t0 = time.perf_counter()
            fn()
            ts.append(time.perf_counter() - t0)
        print(f"{label:58s} first {1e3 * ts[0]:6.1f} ms   median after warm-up {1e3 * np.median(ts[2:]):6.1f} ms")

    r = SimRadio(seed=0)
    run("live view, NTSC 5732 MHz, 20 MSPS, 3<<18 samples (39.3 ms)",
        lambda: r.capture(5732e6, 20e6, 18e6, 3 << 18, fresh=False))
    run("live view, PAL 5865 MHz, 20 MSPS, 1<<20 samples (52.4 ms)",
        lambda: r.capture(5865e6, 20e6, 18e6, 1 << 20, fresh=False))
    run("scan hop with video, 5745 MHz, 61.44 MSPS, 1<<17 samples",
        lambda: r.capture(5745e6, 61.44e6, 56e6, 1 << 17, gain=40))
    run("scan hop with video, 5745 MHz, 61.44 MSPS, 1<<18 samples",
        lambda: r.capture(5745e6, 61.44e6, 56e6, 1 << 18, gain=40))
    run("scan hop with Wi-Fi, 5500 MHz, 61.44 MSPS, 1<<18 samples",
        lambda: r.capture(5500e6, 61.44e6, 56e6, 1 << 18, gain=40))
    run("scan hop, empty, 5400 MHz, 61.44 MSPS, 1<<18 samples",
        lambda: r.capture(5400e6, 61.44e6, 56e6, 1 << 18, gain=40))
    run("classify capture, 5800 MHz, 20 MSPS, 1<<17 samples, auto gain",
        lambda: r.capture(5800e6, 20e6, 18e6, 1 << 17))
    hops = [5325e6 + 20e6 + 40e6 * i for i in range(17)] + [2380e6 + 40e6 * i for i in range(4)] \
        + [1060e6 + 40e6 * i for i in range(9)]
    t0 = time.perf_counter()
    for fc in hops:
        r.capture(fc, 61.44e6, 56e6, 1 << 18, gain=40)
    print(f"{'full sweep, 30 hops of 1<<18 samples at 61.44 MSPS':58s} total {1e3 * (time.perf_counter() - t0):6.1f} ms")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m fpvscan.synth",
                                description="Synthetic FPV video signals and a simulated radio.")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("patterns", help="write the built-in test pictures as PNG")
    a.add_argument("--out", default="out/synth/patterns", help="output directory")
    a.add_argument("--standard", default="both", choices=["NTSC", "PAL", "both"])
    a.add_argument("--frame", type=int, default=0, help="frame number for the animated pattern")
    a.set_defaults(fn=_cmd_patterns)

    a = sub.add_parser("capture", help="write a synthetic capture in the recording format")
    a.add_argument("--out", required=True, help="output path (.npy and .json are written)")
    a.add_argument("--scene", action="store_true",
                   help="capture the default scene through the simulated receiver instead of one clean video signal")
    a.add_argument("--standard", default="NTSC", choices=["NTSC", "PAL"])
    a.add_argument("--pattern", default="geometry", help="built-in pattern: bars, geometry, animated, grey, black, white")
    a.add_argument("--image", help="picture file to transmit instead of a built-in pattern")
    a.add_argument("--fc", type=float, default=5732.0, help="centre frequency, MHz")
    a.add_argument("--fs", type=float, default=20.0, help="sample rate, MSPS")
    a.add_argument("--bw", type=float, default=0.0, help="RF bandwidth, MHz (scene only; default 0.9 fs)")
    a.add_argument("-n", type=int, default=0, help="number of samples (overrides --duration)")
    a.add_argument("--duration", type=float, default=0.1, help="seconds")
    a.add_argument("--gain", type=float, default=None, help="receiver gain, dB (scene only; default auto)")
    a.add_argument("--snr", type=float, default=None, help="carrier-to-noise ratio over the full bandwidth, dB")
    a.add_argument("--amplitude", type=float, default=500.0, help="carrier amplitude in ADC counts")
    a.add_argument("--t0", type=float, default=0.0, help="source time of the first sample, s")
    a.add_argument("--ppm", type=float, default=0.0, help="camera clock error, ppm")
    a.add_argument("--offset", type=float, default=0.0, help="carrier frequency error, kHz")
    a.add_argument("--deviation", type=float, default=5.5, help="sync tip to peak white, MHz")
    a.add_argument("--audio", type=float, default=6.5, help="audio subcarrier, MHz (0 for none)")
    a.add_argument("--preemphasis", choices=["525", "625"], default=None, help="CCIR-405 video pre-emphasis")
    a.add_argument("--invert", action="store_true", help="inverted video polarity (sync tips at the highest frequency)")
    a.add_argument("--mono", action="store_true", help="no colour")
    a.add_argument("--multipath", type=float, default=0.0, help="relative amplitude of a 60 ns echo")
    a.add_argument("--seed", type=int, default=0)
    a.set_defaults(fn=_cmd_capture)

    a = sub.add_parser("scene", help="list the emitters of the default scene")
    a.set_defaults(fn=_cmd_scene)

    a = sub.add_parser("bench", help="time the simulated radio")
    a.set_defaults(fn=_cmd_bench)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
