---
name: FPVideoDet
description: Quick rebuild of the fpvscan project (ADALM-Pluto SDR scanner for the FPV drone video bands that classifies what is on the air and shows analog FM video, NTSC/PAL, as a live picture, with a desktop GUI, headless mode and simulator), with shortened verification - a 30 s soak, one test run, no optional measurements. Use this when someone wants the drone video demo running again quickly ("quick rebuild", "just get it running", "set up the demo fast") and does not need stability measurements. For a full re-verification, a long soak, porting, or re-deriving modules, use FPVideoDetection instead.
---

# FPVideoDet: quick rebuild of the FPV video scanner and demodulator

This is the fast variant of the FPVideoDetection skill. It installs the same code
and ends with the same application, but verifies less: a 10-scan soak of the
5.8 GHz band in place of 60 scans of all three bands, one full pytest run instead
of four, a 3 s picture-rate run, and no colour watch. Every check that shows the
build works (live signal identified, a live frame and a GUI screenshot looked at,
network isolation, a clean test run) is still there. When a full stability
measurement is wanted, use FPVideoDetection.

This skill takes an empty directory and a Linux machine with an ADALM-Pluto to a
working, verified copy of `fpvscan`: one command opens a window that sweeps the
FPV bands, lists what it finds, and shows the strongest analog feed as live
colour video.

Everything needed is in this folder. Nothing here depends on the machine or the
conversation in which the project was first built.

| File | Read it when |
|---|---|
| `SKILL.md` | always: the steps, in the order the project was built |
| [decisions.md](decisions.md) | you need to know why something is the way it is, or before changing it |
| [troubleshooting.md](troubleshooting.md) | a step's check fails; every error met during the original build is there |
| `scripts/check_env.sh`, `scripts/find_pluto.sh` | step 1 |
| `scripts/bringup/01..09_*.py` | steps 3, 4, 5, 8 and 11: measure the radio, find the signal, record, time, watch, soak |
| `scripts/install_stage.sh` + `scripts/project/` | steps 2, 5, 6, 7, 9, 11: the reference implementation, installed one stage at a time |
| `scripts/briefs/` | step 2 (the project brief), and when asked to re-derive a module with an agent instead of installing it |

## Prerequisites

- **OS:** Linux with a desktop session. Built and tested on Ubuntu 26.04, x86-64.
  Without a desktop everything except watching the window still works.
- **Tools:** Python 3.14 with the `venv` module (3.10 or newer should work but is
  untested), git, libiio 0.x (0.26 was used) with `iio_info` and `iio_attr`
  (Ubuntu packages `libiio0`, `libiio-utils`), and internet access to PyPI.
  `strace` is optional (one check in step 10).
- **Python packages**, installed into a virtual environment in step 2: numpy,
  scipy, pylibiio 0.25 (not 1.0), pillow, PyQt6, pyqtgraph, pytest. The exact
  versions used are in `scripts/project/requirements-lock.txt`.
- **Hardware:** an ADALM-Pluto on USB, able to tune to 6 GHz (the "AD9361" tuning
  range; step 1 checks this), with an antenna for the band. For the live steps,
  an analog FPV video transmitter with a camera, switched on nearby. Without a
  transmitter, or without a Pluto at all, do every step that is not marked
  **live** and use the simulator (`--sim`) in place of the radio.
- **Credentials (names only, no values are needed or stored here):** none for a
  normal rebuild. `sudo` on the machine only if libiio is missing. The Pluto's
  root SSH password only if its tuning range has to be extended, which changes
  the device persistently and is the owner's decision.

Four rules hold throughout, because each was learned the hard way (see
decisions.md): receive only, never transmit; open only the Pluto, by an explicit
URI; never scan the network for IIO devices (`iio_info -s` opens a connection to
every one it finds); never change the Pluto's persistent configuration.

## How the code gets there

By default each step installs one stage of the reference implementation with
`scripts/install_stage.sh` and then verifies it on your machine. That is fast and
repeatable. The original modules were written by agents working in parallel from
the briefs in `scripts/briefs/`; use those instead of the installer only when
asked to re-derive a module or to port it to different hardware. Expect that
route to take tens of minutes per module and to give code that differs from the
reference.

## Conventions

Run every command from the project root (the directory being built). Set these
once per shell:

```bash
SKILL=.claude/skills/FPVideoDet           # wherever this SKILL.md is
PY=.venv/bin/python
```

Where shell state does not persist between commands, set both again each time.

If the Pluto is not at `ip:192.168.2.1`, add `--uri <URI>` (from step 1) to every
command that talks to the radio. The skill's scripts end with a `RESULT:` line;
that line is the check. A live check can also fail because the transmitter went off or was
moved while it ran: the scripts say so when they can tell, and running the step
again is then the remedy.

## Steps

### 1. Check the machine and find the Pluto

```bash
bash $SKILL/scripts/check_env.sh
bash $SKILL/scripts/find_pluto.sh
```

**Check:** `RESULT: ready`, then `RESULT: use --uri <URI> ... the 5.8 GHz band is reachable`.
Note the URI, and keep the "Facts for PROMPT.md" block that `check_env.sh` prints.

**If it fails:** each `MISSING` line names the package to install. For the Pluto
see troubleshooting.md, "Pluto not found" and "Pluto tunes only to 3.8 GHz".
With no Pluto at all, continue with the steps not marked live.

### 2. Create the project, the environment and the brief

```bash
git init -q
git config user.email >/dev/null && echo "git identity ok" || echo "no git identity: skip the commit lines in steps 5 and 11"
bash $SKILL/scripts/install_stage.sh base .
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
$PY -c "import numpy, scipy, iio, PIL, PyQt6, pyqtgraph, pytest; print('deps ok, libiio', iio.version)"
cp $SKILL/scripts/briefs/project-brief-template.md PROMPT.md
```

`PROMPT.md` is the project brief: what an agent or a reviewer is given to
understand the project. Its `[[double-bracketed]]` parts are filled from step 1
(machine facts, URI, firmware, tuning range) and from steps 3 and 4 (throughput,
what is on the air). Which other IIO devices on the network must not be touched
is a question for the owner; never answer it by scanning. Finish the brief at the
end of step 4.

**Check:** the import line prints `deps ok, libiio (0, 26, ...)` (any 0.x).

**If it fails:** troubleshooting.md, "pip refuses to install", "pylibiio", and
"A newer package breaks something" (install `requirements-lock.txt` instead).

### 3. Bring up the radio and measure the link (live)

```bash
$PY $SKILL/scripts/bringup/01_burst_timing.py
$PY $SKILL/scripts/bringup/05_throughput.py
```

**Check:** `RESULT: PASS: full-length bursts at every rate`, and a throughput
line. Expect about 20 MB/s over `ip:` and 30 MB/s over `usb:` on USB 2.0. These
two numbers explain the whole design: a video feed needs 80 MB/s continuously,
the link gives a third of that, so the application captures one contiguous
burst at a time.

**If it fails:** troubleshooting.md, "Short or failed captures".

### 4. Find the test signal and identify it (live)

```bash
$PY $SKILL/scripts/bringup/02_rough_sweep.py              # add --band 2.4G --band 1.2G if 5.8G is empty
$PY $SKILL/scripts/bringup/03_capture.py --freq <MHz from the sweep> --out recordings/first_look
$PY $SKILL/scripts/bringup/04_analyse.py recordings/first_look
grep -n '\[\[' PROMPT.md || echo "brief complete"        # after filling in the brief
```

The sweep lists wide continuous signals strongest first. A video feed is
typically 10 to 20 MHz wide and tens of dB over the floor. Narrower entries
beside it are usually clusters of unrelated carriers; the finished application
does not list those.

**Check:** `RESULT: analog FM video, NTSC` (or `PAL`). Write down the frequency
`F` in MHz and the standard; later steps use them. Then complete `PROMPT.md`;
the last command prints `brief complete` when no placeholder is left.

The bandwidth and level these scripts print are rough (the sweep counts every
1 MHz bin above the floor, skirts included). The figures to quote for the feed
are the ones the application's scan table gives in step 8.

**If it fails:** "no line sync" on a strong signal usually means the sweep named
a ghost or a non-video signal: try the next candidate. See troubleshooting.md,
"Signal shows up at the wrong frequency" and "No line sync in a capture". If the
transmission is real but not analog video (a digital link), stop and tell the
person you are working for: decoding it is out of scope. With no transmitter,
skip to step 5 and leave out the recording command.

### 5. Install the foundation and record a dataset

The commit lines here and in step 11 are a convenience. Skip them when there is
no git identity (step 2 told you) or the person you work for does not want
commits, and say so in your report. `git add -A` would also stage this skill
when it lives under the project directory, so the first line below keeps it out;
leave that line out only if you were asked to version the skill with the project.

```bash
grep -qx '.claude/' .gitignore || echo '.claude/' >> .gitignore
bash $SKILL/scripts/install_stage.sh foundation .
PYTHONPATH=. $PY -c "from fpvscan.radio import PlutoSource, ReplaySource; from fpvscan.probe import probe_video; print('foundation ok')"
$PY $SKILL/scripts/bringup/06_record_dataset.py --freq <F>          # live; add --other 2437 for a Wi-Fi example
git add -A && git commit -q -m "Foundation: radio layer, shared types, channel table, video probe"
```

The foundation is the radio layer (`fpvscan/radio.py`: receive-only burst
capture, a new buffer after every retune, auto-ranging gain, sweeps over `ip:`
and streaming over `usb:`), the shared data types every other module is written
against, the FPV channel table, and a fast line-sync test. The dataset is what
the demodulator is checked against offline in step 6, and the project's tests
use it from then on.

**Check:** `foundation ok`, then `RESULT: PASS. Feed is <standard>; dataset in recordings/`.

**If it fails:** troubleshooting.md, "No line sync in a capture" and "Clipped
captures". If `git commit` complains about identity, see "git commit fails".

### 6. Install the three signal modules

```bash
bash $SKILL/scripts/install_stage.sh demod .
bash $SKILL/scripts/install_stage.sh synth .
bash $SKILL/scripts/install_stage.sh scanner .
PYTHONPATH=. $PY -m fpvscan.demod recordings/video_20M_auto --out out/demod --max-frames 2    # needs step 5's recording
```

These are the video demodulator, the signal simulator and the
scanner/detector/classifier. In the original build three agents wrote them at
the same time, each owning its own files, with only the scanner agent allowed
to use the radio.

The test suite is not run here: the single full run in step 9 covers these
modules. If you need to localise a fault, run
`PYTHONPATH=. $PY -m pytest tests -q` here (`140 passed, 33 skipped` with step 5's
dataset, `133 passed, 40 skipped` without).

**Check:** open the PNG the demodulator wrote under
`out/demod/` and look at it: it must be a recognisable, stable picture of what
the camera sees. Metrics are not a substitute for looking.

**If it fails:** troubleshooting.md, "Tests fail or are skipped" and "Picture".

### 7. Install the application layer and run it on the simulator

```bash
bash $SKILL/scripts/install_stage.sh app .
./fpvscan.sh scan --sim
./fpvscan.sh run --sim --out out/sim --frames 2
```

**Check:** the simulated scan lists analog video on R3 (NTSC) and A1 (PAL), a
probable digital video link near 5800 MHz, and Wi-Fi as bursty.
`out/sim/frames/` holds four PNGs; open one and see a test pattern with
readable text and colour bars.

**If it fails:** troubleshooting.md, "Tests fail or are skipped".

### 8. Run the headless pipeline against the real signal (live)

```bash
./fpvscan.sh run --out out/live --frames 8
$PY $SKILL/scripts/bringup/07_fps.py --freq <F> --standard <NTSC|PAL>        # 3 s per mode
```

**Check:** the table lists your feed as `Analog FM video (<standard>)` on the
right channel, the summary says `8/8 locked`, and `07_fps.py` prints
`RESULT: PASS` with roughly 11 / 16 / 21 pictures per second for quality /
balanced / fast on USB 2.0. Open `out/live/frames/*.png` and
`out/live/spectrum.png` and look at them.

The colour watch (`09_colour_watch.py --freq <F> --standard <NTSC|PAL> --seconds 30`)
is not part of the quick path. Run it only when asked about colour stability. It
is a measurement, not a gate: it reports how steady the hue is from picture to
picture. On an undisturbed link it passes; when people or the
transmitter are moving it reports hue jumps, which is a property of NTSC over
multipath and not a fault in the build (troubleshooting.md, "Picture").

**If it fails:** troubleshooting.md, "Scan misses the feed", "False video
reports", "Picture" and "Low picture rate".

### 9. Install the desktop application and check it by screenshot

```bash
bash $SKILL/scripts/install_stage.sh gui .
PYTHONPATH=. $PY -m pytest tests -q                  # the one full test run
QT_QPA_PLATFORM=offscreen ./fpvscan.sh gui --sim --screenshot out/gui/sim.png --after 12
QT_QPA_PLATFORM=offscreen ./fpvscan.sh gui --screenshot out/gui/live.png --after 14     # live
```

**Check:** pytest reports no failures (`181 passed` with step 5's dataset, one
more if `--other` was used, `174` without; the skipped tests need captures from
the original site, which are deliberately not shipped). Both screenshot commands print `Saved screenshot` and exit 0. Open
the screenshots: a picture top left, the detections list top right, the sweep
spectrum along the bottom with one panel per band, and the state line reading
`Viewing <channel> · <MHz> · <standard>`.

**If it fails:** troubleshooting.md, "GUI" and "Tests fail or are skipped".

### 10. Independent review

The reference implementation already contains the fixes from the review done in
the original build (listed in decisions.md, "What the independent review
found"). Skip the review when every module was installed verbatim with
`install_stage.sh`, and say in your report that it was skipped. Repeat it only if
you regenerated or changed code: give
`scripts/briefs/agent-review.md` to a fresh agent that has not seen your work,
and fix what it confirms.

One of its findings is worth re-checking on any machine, because it is about
other people's hardware: the application must contact nothing but the Pluto.

```bash
grep -rn "scan_contexts\|iio_info -s" fpvscan            # must print nothing
mkdir -p out && strace -f -e trace=connect -o out/connect.txt $PY -c "import sys; sys.path.insert(0, '.'); from fpvscan.radio import PlutoSource; r = PlutoSource(); r.close()"
grep -o 'inet_addr("[^"]*")' out/connect.txt | sort | uniq -c
```

**Check:** the first grep prints nothing; the only address the trace lists is
the Pluto's. Without `strace`, the grep alone is the check.

**If it fails:** something is scanning the network for IIO devices; see
troubleshooting.md, "Other IIO devices are being contacted".

### 11. Short soak, finish the documentation, commit

```bash
bash $SKILL/scripts/install_stage.sh docs .
$PY $SKILL/scripts/bringup/08_soak.py                                # live; 10 scans of 5.8G, ends with mean and slowest scan time
./fpvscan.sh scan --scans 3                                          # live; all three ranges, ends with mean and slowest scan time
git add -A && git commit -q -m "fpvscan: scanner, demodulator, simulator, GUI"
```

The soak takes about 30 s and prints a progress line every five scans. For the
full soak of FPVideoDetection, pass `--scans 60 --band 5.8G --band 2.4G --band 1.2G`
(about four minutes). No tests run here: the docs stage installs only `README.md`,
and step 9 already ran the full suite on the finished code.

In `README.md`, the section "Measured on the development setup" describes the
original machine. Replace it with your own results:

| README item | Source |
|---|---|
| the set-up sentence above the table | step 1 (Pluto, firmware) and step 4 (frequency, standard, SNR from step 8's table) |
| full sweep of all three ranges | the summary line of `scan --scans 3` (say it is 3 scans) |
| 5.8 GHz range only | the soak's `scan time mean ... slowest ...` line |
| picture rates, decode time | `07_fps.py` in step 8 |
| repeated live scans | the soak's summary line: 10 scans of the 5.8 GHz range only, not the original's 100 of all three ranges. Say so in the README |
| the paragraph that starts "Earlier, while the link was disturbed" | delete it, or describe your own misses if the soak had any |
| the paragraph about `run` being slower | keep it; it describes the software |

**Check:** `RESULT: PASS` from the soak (at most one scan missed the feed,
nothing else reported as analog video).

**If it fails:** if the soak says the misses had no carrier, the transmitter was
off the air for a while: confirm with `07_fps.py` and run the soak again.
Otherwise see troubleshooting.md, "Scan misses the feed" and "False video
reports".

### 12. Run it

```bash
./fpvscan.sh                 # desktop application; close the window to stop
./fpvscan.sh --sim           # the same on a simulated scene, no hardware
```

**Check:** the window opens, scans, selects the strongest analog feed and shows
moving video. If you cannot see the screen, confirm from outside: the process is
alive, and `iio_attr -u <URI> -c ad9361-phy altvoltage0 frequency` reads the
feed's measured carrier, within about 0.2 MHz of `F`.

Working unattended, do not leave a window open that nobody will close. Prove
the application starts on the real display with
`./fpvscan.sh gui --screenshot out/gui/final.png --after 14` (no
`QT_QPA_PLATFORM`), which exits on its own, and look at the screenshot.

## What to report when you finish

What is on the air (frequency, channel, standard, and the bandwidth and SNR
from the application's scan table, which vary a little from scan to scan); the scan time
and picture rates you measured; which steps you ran live and which on the
simulator; anything that failed or was skipped, with the output; and the paths
of a live frame, the spectrum picture and a GUI screenshot. If there is no
picture, say so plainly and show what there is.

Also say that this was the quick rebuild and which checks it shortened or left
out compared with FPVideoDetection: the 10-scan 5.8 GHz soak (not 60 scans of all
three bands), one pytest run, the 3 s picture-rate run, the colour watch not run,
and whether the independent review was skipped.
