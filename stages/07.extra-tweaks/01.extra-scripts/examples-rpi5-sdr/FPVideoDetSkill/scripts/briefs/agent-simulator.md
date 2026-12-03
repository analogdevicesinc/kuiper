# Agent brief: signal simulator (`fpvscan/synth/`)

Give this to one agent. It needs `PROMPT.md`, the installed foundation stage and
the recordings. It must not use the radio, and it must not read the decoder or
the scanner: its value is that it is an independent implementation.

---

You are the simulator agent, one of several working in parallel in this project directory. Read `PROMPT.md` first. Build the synthetic signal generator and a simulated radio. Do the work yourself; do not spawn further agents.

## Why this exists

Ground truth for automated tests (a decoder must recover a known picture, a classifier must reject known non-video signals) and a hardware-free way to run the whole application (`--sim`). Write it from the video standards, not from the decoder's or the scanner's code: do not read or depend on `fpvscan/demod/`, `scan.py`, `detect.py` or `classify.py`.

## What to build

A package `fpvscan/synth/` exporting:

- Composite video encoding for NTSC (525 lines, 59.94 fields/s, 15734.264 Hz, 3.579545 MHz subcarrier) and PAL (625 lines, 50 fields/s, 15625 Hz, 4.43361875 MHz subcarrier with the V-axis switch and swinging burst): correct line and field structure including equalising pulses, serrated vertical sync, interlace, blanking, colour burst and standard levels. Input is an RGB image or a named built-in pattern; output is the composite baseband at a chosen sample rate. Patterns: colour bars; a geometry pattern (grid, circle, corner markers, large text giving standard and frame number) that makes tearing, roll, wrong field order and wrong aspect ratio obvious; an animated variant so a live view visibly updates.
- FM modulation onto a complex carrier: settable deviation and polarity (default: sync tips at the lowest frequency, about 5.3 MHz from sync tip to peak white), optional audio subcarrier at 6.0 or 6.5 MHz, optional pre-emphasis.
- Channel impairments: noise to a target SNR, carrier offset, sample-clock offset in ppm, fading, multipath.
- Non-video emitters: Wi-Fi-like bursty OFDM, a continuous OFDM-like signal standing in for a digital video link, an unmodulated carrier, a Bluetooth-like hopper.
- `SimRadio(scene, ..., realtime=False)` implementing the `RadioSource` protocol in `fpvscan/types.py`. `capture` renders whatever falls inside the requested passband in ADC counts like the real receiver: noise floor, gain scaling, clipping near +/-2047 with `Capture.clipped`, filter roll-off, a small LO-leakage spike at DC, and attenuated aliases of strong emitters just outside the Nyquist band. Video emitters advance in simulated time between captures.
- `default_scene()`: an NTSC feed and a PAL feed on well-separated 5.8 GHz channels, a bursty Wi-Fi emitter, a continuous digital-link stand-in, and something in the 2.4 GHz range.
- `reference_picture(...)` giving the picture a decoder should recover, and `python -m fpvscan.synth --help`.

Speed: one 39 ms capture at 20 MSPS of the default scene well under 100 ms after warm-up; a 61.44 MSPS scan hop a few tens of ms.

## Check it against reality

Compare the synthetic signal of the standard that is on the air with `recordings/video_20M_auto`: FM-demodulated level histogram, line period, sync pulse width, burst position and frequency, RF spectrum and envelope statistics. `fpvscan.probe.probe_video` (read-only for you) should accept your NTSC and PAL signals with the right standard and reject your noise, carrier and OFDM signals. Look at your patterns: dump them as PNG and open them.

## Rules for sharing the directory

- You own `fpvscan/synth/` and `tests/test_synth*.py`. Do not edit any other file.
- Do not touch the radio. Do not run git commands that change state.
- Tests must pass without hardware and without `recordings/`.
- Scratch output goes under `out/synth/`.

## Report back

Short and factual: the API as implemented, render timings, how the synthetic signal compares with the real recording (numbers), what `probe_video` says about each emitter type, what is simplified or unverified, and any change you need in the shared files.
