# Agent brief: scanner, detector, classifier

Give this to one agent. It needs `PROMPT.md`, the installed foundation stage and
the recordings. It is the only agent allowed to use the radio while the modules
are being built in parallel.

---

You are the scanner agent, one of several working in parallel in this project directory. Read `PROMPT.md` first. Build the scan, detect and classify side of the application. Do the work yourself; do not spawn further agents.

## What to build

Modules `fpvscan/scan.py`, `fpvscan/detect.py`, `fpvscan/classify.py`. You also own `fpvscan/probe.py` (keep `probe_video(cap) -> VideoProbe` and `fm_discriminate` working with their signatures; improve the internals as the evidence demands).

Public API (the front end is written against exactly this):

- `fpvscan.scan.Scanner(radio, ranges=None, ...)` with `sweep(progress=None) -> Spectrum`. `ranges` is a list of `(f_lo_hz, f_hi_hz)`; default is all ranges in `fpvscan.channels.SCAN_RANGES`, 5.8 GHz first.
- `fpvscan.detect.find_candidates(spectrum) -> list[Candidate]`.
- `fpvscan.classify.classify(radio, candidate) -> Optional[Detection]`: retunes onto the candidate, captures, measures, and returns a `Detection`, or `None` if the candidate is not really there.
- `fpvscan.scan.scan(radio, ranges=None, progress=None, on_detection=None) -> ScanResult` with `.spectrum` and `.detections` (strongest analog video first). `progress(stage, fraction, spectrum_so_far)` is called per hop so a GUI can draw the sweep as it happens.

Every `Detection` gets: centre frequency, occupied bandwidth, power, SNR, duty cycle, nearest FPV channel, `kind`, a human-readable `label`, `standard` for analog video, and a confidence.

## What has to be right

1. Without being told a frequency, a default scan finds the test transmission and reports it as analog FM video with the right standard and channel, centre frequency right to within about 1 MHz. Report the carrier's nominal centre, not a spectral peak: FM video spectra are lopsided.
2. No false analog-video reports across many repeated scans. Wi-Fi, Bluetooth and noise must not be labelled analog video. A line-rate autocorrelation score alone is not enough (clipped 2.4 GHz traffic has scored 0.29 against a 0.35 threshold): harden the decision with more evidence (a compact sync pulse, line-rate accuracy, agreement between independent parts of the capture).
3. Ghosts are rejected. A strong signal just outside a hop's Nyquist band folds back through the analog filter skirt. A candidate is real only if it is still there when the receiver is retuned onto it.
4. Bursty signals are characterised as bursty (duty cycle from a time-resolved view), and continuous wideband noise-like signals are labelled probable digital video link. Say "probable", keep the heuristic simple, and unit-test it with a synthetic OFDM-like signal.
5. Front-end artefacts stay out of the results: the LO leakage spike at each hop centre, filter roll-off at hop edges, clipping. Choose the sweep gain deliberately and refer power readings to a common gain. Quote SNR against the noise of the capture that measured the power.
6. Speed: a full default sweep in a few seconds; classification well under a second per candidate.

## Hardware

You have exclusive use of the Pluto during this phase, through `fpvscan.radio.PlutoSource()` only. Receive only. Remember the stale-buffer trap: after a retune only a newly created buffer holds post-retune samples, which is what `capture(..., fresh=True)` gives you. Record what you need for offline work into `recordings/` under names starting with `sweep_`.

## Rules for sharing the directory

- You own `fpvscan/scan.py`, `detect.py`, `classify.py`, `probe.py`, and `tests/test_scan*.py`, `test_detect*.py`, `test_classify*.py`, `test_probe*.py`. Do not edit any other file; if `PlutoSource` needs a change, work around it and say precisely what to change.
- Do not depend on `fpvscan/demod/` or `fpvscan/synth/`.
- Do not run git commands that change state.
- Tests must pass without hardware and without `recordings/`.
- Scratch output goes under `out/scan/`.

## Report back

Short and factual: the API as implemented; what a default scan reports now; sweep and classification timings; how many repeated live scans you ran and how many false or missed results there were; what the other signals on the air turned out to be; what is heuristic or unverified; any change you need in the shared files.
