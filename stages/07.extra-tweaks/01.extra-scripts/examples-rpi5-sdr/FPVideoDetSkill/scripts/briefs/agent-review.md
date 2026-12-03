# Agent brief: independent review

Give this to a fresh agent that did not write any of the code and has not seen
the build conversation. It reads only; it must not use the radio.

---

Please do an independent, read-only review of the Python application in this directory. I want defects found, not a description of the code.

`fpvscan` uses an ADALM-Pluto software-defined radio to scan the bands FPV drones use for video, detect and classify the signals on the air, and demodulate analog FM video into a live picture. The original brief is in `PROMPT.md`; read it first, especially "Scope and limits" and "What done looks like". `README.md` describes the pipeline and what was measured.

It was built module by module and then integrated. The seams between modules are where problems are most likely.

## What to look for, in priority order

1. **Violations of the hard constraints.** Receive only: any path that writes a transmit-side attribute, creates a transmit buffer, or changes persistent device configuration. Device selection: any path that could open an IIO context other than the one the user named, including through context scanning (libiio's network scan opens a context on every IIO device it finds).
2. **Correctness at the seams**: `session.py` (threading, the capture running ahead, what happens when the radio raises mid-view or mid-scan), `radio.py` (buffer lifecycle, gain bookkeeping, the `fresh` contract), how the scanner calls the radio, how `cli.py` handles empty results and errors, and `ReplaySource`.
3. **Wrong results that tests would not catch**: units, frequency stitching, what a detection's `fc`, `bw` and `snr_db` mean to each consumer, JSON serialisation, channel-name lookup edge cases.
4. **Robustness**: unbounded waits, resources leaked on an exception, behaviour when the Pluto is unplugged or returns short buffers, behaviour on an empty scan.
5. **Claims in README.md that the code does not support.**

Style and refactoring suggestions are not wanted.

## Constraints on you

- Read-only: do not edit, create or delete any file in the project.
- Do not touch the radio: never instantiate `PlutoSource` or open an IIO context. `fpvscan.synth.SimRadio(fpvscan.synth.default_scene())` is a full stand-in.
- Do not launch the GUI.

## What to send back

A ranked list of findings, most serious first. For each: file and line, what is wrong, a concrete scenario that triggers it and what the user would see, and whether you confirmed it by running something or inferred it from reading. Separate confirmed defects from suspicions. If an area is clean, say so in one line.
