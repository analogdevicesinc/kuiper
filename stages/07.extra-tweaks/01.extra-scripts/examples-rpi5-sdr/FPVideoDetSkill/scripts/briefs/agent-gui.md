# Agent brief: desktop application (`fpvscan/gui.py`)

Give this to one agent after the demodulator, simulator, scanner and app stages
exist. It develops against the simulation only; the live GUI test is done
afterwards by whoever holds the radio.

---

You are the GUI agent. Read `PROMPT.md` first. Build the desktop front end. Do the work yourself; do not spawn further agents.

## What to build

`fpvscan/gui.py` exposing `main(args) -> int`. `fpvscan/cli.py::cmd_gui` calls it with the parsed arguments of the `gui` subcommand: `uri`, `sim`, `replay`, `band`, `ranges`, `verbose`, `mode`, `screenshot`, `after`. Build on `fpvscan.session.Session`, `open_radio(..., realtime=True)` and `parse_ranges`; do not re-implement scanning or decoding. Use PyQt6 and pyqtgraph.

The window shows three things at once:

1. **The sweep spectrum**, drawn hop by hop as it is acquired (the scanner calls `progress(stage, fraction, spectrum_so_far)`). One panel per scanned band on a shared power axis. Mean-power trace, max-hold trace, a translucent wash over each detection's bandwidth coloured by class, a label on analog feeds, a legend, and a crosshair readout of frequency and power. Clicking a detection selects it.
2. **The detections list**: channel, frequency, class, standard, bandwidth, SNR, duty cycle, confidence. Selecting an analog feed starts viewing it. Selecting anything else says, in the video area, why there is no picture.
3. **Live video** from the selected feed, aspect ratio preserved, with a status line: channel, frequency, standard, locked or not, pictures per second, colour or monochrome. After a scan the strongest analog feed is selected automatically.

The receiver has one chain, so the application is always in exactly one state: connecting, scanning, viewing, idle, or radio error. Show it at all times. Provide: Rescan; optional automatic rescans every N seconds (off by default); band selection; viewer mode (`quality`, `balanced`, `fast`); a colour toggle; a button that saves the current picture as PNG. After a rescan, keep viewing the same feed if it is still there.

All radio work runs on a worker thread; the window stays responsive during a sweep and closes promptly. Radio errors surface as a readable message with a way to retry.

`--screenshot PNG --after SECONDS` saves a grab of the whole window and exits with status 0, and works with `QT_QPA_PLATFORM=offscreen`: that is how the UI is verified without a person at the screen.

## Look and feel

Dark theme, using the tokens in `fpvscan/plotstyle.py`: the spectrum trace is one fixed colour, analog video another, digital links a third, other signals grey; colour follows the signal class; text is always in the text inks, with a coloured dot beside it. The video gets the most room.

## Verify by looking

Run against the simulation (`./fpvscan.sh gui --sim --screenshot out/gui/sim.png --after 12` with `QT_QPA_PLATFORM=offscreen`) and open the screenshots. Check: a picture in the video area, every band panel drawn, labels that do not collide, the table readable, the state indicator correct, nothing clipped at the default size and at about 1280x720. Also capture the other states: mid-scan, a non-video detection selected, and an error (`--uri ip:192.0.2.1`, an unreachable test address).

## Rules

- You own `fpvscan/gui*` and `tests/test_gui*.py`. Do not edit other files.
- Do not touch the radio: `--sim` or `--replay` only.
- Do not run git commands that change state.
- Tests run offscreen against `SimRadio` and skip if PyQt6 cannot be imported.

## Report back

What the window does, the screenshots to look at, what was verified and how, what does not work or could not be checked, and any change you need in `session.py` or `cli.py`.
