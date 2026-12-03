# Agent brief: video demodulator (`fpvscan/demod/`)

Give this to one agent. It needs `PROMPT.md` (the project brief), the installed
foundation stage (`fpvscan/types.py`, `radio.py`, `probe.py`) and the recordings
made by `06_record_dataset.py`. It must not use the radio.

---

You are the video-demodulator agent, one of several working in parallel in this project directory. Read `PROMPT.md` first. Build the analog video decoder package `fpvscan/demod/`. Do the work yourself; do not spawn further agents.

## What to build

`fpvscan/demod/` turns a `Capture` (see `fpvscan/types.py`) of FM composite video into pictures. Public API, exported from `fpvscan/demod/__init__.py`:

- `class VideoDecoder(standard=None, colour=True, ...)` with `decode(cap: Capture) -> list[Frame]` and `reset()`. It is stateful across calls: once it knows the standard, polarity and levels it keeps them. Consecutive captures are not contiguous with each other (burst capture), so line timing has to be re-acquired inside every capture. `decode` returns the complete pictures found in that capture (normally one for a ~39 ms buffer). Fill in `Frame.locked`, `Frame.quality`, `Frame.colour`, `Frame.standard` honestly: the front end shows them.
- `recommended_capture(standard=None, mode="quality") -> dict` with keys `fs`, `bw`, `n`: the capture the viewer should request. The link moves about 32 MB/s over USB 2.0 (8 MSPS-equivalent), so a 36 ms buffer at 20 MSPS arrives about 11 times a second. Offer a "quality" mode (full interlaced frame), and "balanced" (lower sample rate) and "fast" (single field) modes that trade resolution for frame rate. Evaluate picture quality at lower rates by resampling the recordings and say what you chose and why.
- A command-line self-test: `python -m fpvscan.demod <recording> --out <dir>` writes the decoded frames as PNG.

Requirements, in priority order:

1. A stable, recognisable monochrome picture from the real recordings: no horizontal tearing, no vertical roll, correct line order for both fields, sensible black and white levels, 4:3 output (640x480 for NTSC, 768x576 for PAL).
2. Colour: decode chroma against the colour burst (NTSC), then PAL with the V-axis switch. If colour is not clean, fall back to monochrome for that frame and set `Frame.colour=False`.
3. PAL and NTSC both, whichever is not on the air validated against a synthetic signal. Another agent is writing an independent generator (`fpvscan/synth`); write whatever minimal test encoder you need inside your own tests, and cross-check against theirs when it exists.
4. Robustness: auto-detect the standard from measured timing, auto-detect polarity, tolerate a carrier offset of a few MHz (`video_offs_20M`, `video_wide_61M44`), ignore the audio subcarriers, do not report `locked=True` on garbage, and return an empty list on non-video input (`noise_*`, `other_*`).
5. Speed: decoding one 39 ms buffer at 20 MSPS takes well under 100 ms. Vectorised NumPy/SciPy only.

## Material

Recordings in `recordings/` (load with `fpvscan.radio.load_capture`): `video_20M_auto` (210 ms, the main one), `stream_20M_0..7` (eight consecutive bursts exactly as the live viewer receives them), `video_offs_20M`, `video_wide_61M44`, `noise_*`, `other_*`. Whether the transmitter uses pre-emphasis is unknown: judge from the recovered waveform.

## Rules for sharing the directory

- You own `fpvscan/demod/` and `tests/test_demod*.py`. Do not edit any other file; if you need a change in a shared file, work around it and ask for it in your report.
- Do not touch the radio. Work from recordings only.
- Do not run git commands that change state.
- Run only your own tests (`PYTHONPATH=. .venv/bin/python -m pytest tests/test_demod*`). Tests must not depend on `recordings/` being present: skip what needs them.
- Put scratch output under `out/demod/`.

## Verify by looking

Save decoded frames as PNG and open them. Check that the picture is recognisable and stable, that consecutive frames from `stream_20M_*` agree with each other, and that colours are plausible. Do not report success on the strength of metrics alone.

## Report back

Short and factual: the API as implemented, what the transmission shows, which recordings decode to a good picture (with paths to PNGs), decode time per buffer, what works for the standard that is not on the air and how it was validated, what does not work or was not tested, and any change you need in the shared files.
