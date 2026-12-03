# fpvscan

Scans the bands FPV drones use for video with an ADALM-Pluto, detects the
downlinks that are on the air, and demodulates analog feeds into a live picture.

- **Analog FM video (NTSC or PAL)** is found, identified and shown.
- **Digital video links** are detected and labelled "probable"; they are not decoded.
- **Everything else** (Wi-Fi, Bluetooth, carriers) is listed as such and never reported as video.

The application only receives. It never writes a transmit attribute and never
creates a transmit buffer.

## Setup

Developed and tested with Python 3.14 on Ubuntu 26.04 with the distribution's libiio 0.26 (`libiio0`). No root access is required.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`pylibiio` is pinned to 0.25 because the 1.0 release on PyPI targets the libiio
1.0 API and does not work with the system's libiio 0.26.

## Running

```
./fpvscan.sh                    # desktop application
./fpvscan.sh run --out out/run  # headless: scan, classify, decode, write files
./fpvscan.sh scan               # headless: one sweep, print the detections
./fpvscan.sh --sim              # desktop application on a simulated scene, no hardware
```

The Pluto is addressed as `ip:192.168.2.1` unless `--uri` says otherwise. The
URI must name one device explicitly (a bare `ip:` or `usb:` is rejected), a
device that is not a Pluto is refused, and no network discovery is performed:
the only other lookup is an enumeration of the local USB bus to find the same
Pluto (matched by serial number) for faster streaming.

### Desktop application

The window shows the live picture, the list of detections and the sweep
spectrum, which is drawn hop by hop as the scan runs. After a scan the
strongest analog feed is selected automatically; click another row, or a
marked signal in the spectrum, to switch. Selecting a signal that is not
analog video says why there is no picture.

The receiver has a single chain, so the application is always in exactly one
state (connecting, scanning, viewing, idle or radio error), shown at the top
left. The picture pauses while a scan runs.

| Control | Effect |
|---|---|
| Rescan (Ctrl+R) | sweep again; the same feed is kept if it is still there |
| Auto rescan every N s | periodic rescans while viewing (off by default) |
| Bands | which ranges the next scan covers |
| Quality / Balanced / Fast | full frame at 20 MSPS, full frame at 14 MSPS, or one field per picture |
| Colour | colour or monochrome decode |
| Save picture (Ctrl+S) | write the current picture as PNG |
| Mouse wheel on the spectrum | zoom in frequency; double-click restores the band |

If the Pluto cannot be opened or disappears while running, the picture area
says so and offers Retry.

`./fpvscan.sh gui --screenshot shot.png --after 12` saves a picture of the
window after 12 seconds and exits (works with `QT_QPA_PLATFORM=offscreen`).

### Headless mode

`./fpvscan.sh run --out DIR` writes:

| File | Content |
|---|---|
| `DIR/detections.json` | every detection (frequency, channel, bandwidth, SNR, duty cycle, class, standard, confidence) and per-feed decode statistics |
| `DIR/spectrum.png` | the stitched sweep with the detections marked |
| `DIR/frames/<channel>_<MHz>MHz_NNN.png` | decoded pictures from every analog feed |

Useful options: `--frames N` (pictures per feed), `--band 5.8G` (repeatable;
`5.8G`, `2.4G`, `1.2G`), `--range 5600:5950` (MHz), `--freq 5732` (skip the
scan and decode that frequency), `--mode quality|balanced|fast`, `--mono`,
`--scans N`, `--sim`, `--replay PATH`. The scan results are written before
decoding starts, so they survive a failure while viewing. Exit status: 0 when
at least one analog feed was found and every feed found gave a picture, 2 when
there was no analog feed or one gave no picture, 1 on an error.

`./fpvscan.sh record --freq 5732 --out recordings/name` saves raw IQ bursts.
A recording made that way holds one frequency at the viewing rate, so replay it
with `--replay recordings/name --freq 5732`. To replay a whole scan, record the
sweep itself with `PYTHONPATH=. .venv/bin/python -m fpvscan.scan --record DIR`
and pass `--replay DIR`.

## How it works

**Burst capture.** An analog FPV feed needs about 20 MSPS, and the Pluto's
USB 2.0 link sustains only about 8 MSPS (32 MB/s over the `usb:` backend, 21
MB/s over `ip:`). Samples inside one IIO buffer are contiguous at any rate, so
everything works in bursts: one buffer, long enough for a whole picture, then
the next. After a retune the buffers queued in the kernel still hold samples
from the old frequency, so the buffer is destroyed and recreated after every
tuning change. Sweeps use the `ip:` backend (faster to retune), viewing streams
over `usb:` (faster to move data).

**Scan.** The receiver steps through the configured ranges at 61.44 MSPS with
overlapping hops; the hop edges and the LO leakage spike at each hop centre are
discarded, and the spectra are stitched with power referred to a common gain.
Default ranges: 5325–5975 MHz, 2360–2520 MHz, 1040–1400 MHz.

**Detect and classify.** Candidates are found in the stitched spectrum, then
the receiver is retuned onto each one. A candidate that is no longer there
(an alias or image of a strong signal elsewhere) is dropped. The rest are
classified from a time-resolved capture:

- *Analog video*: the FM-demodulated baseband repeats at the line rate (15 734
  Hz NTSC, 15 625 Hz PAL) with a single compact sync pulse per line. This, not
  signal strength, is what separates a video transmitter from Wi-Fi.
- *Probable digital video link*: continuous, at least 4 MHz wide, noise-like
  and flat-topped, in the sweep and in two captures.
- *Other*: bursty OFDM (Wi-Fi), narrowband bursts (Bluetooth), constant-envelope
  signals without sync, carriers.

**Demodulate.** Each burst is FM-demodulated; line timing is tracked across the
whole burst rather than taken from individual sync pulses, the vertical
interval is located to place lines in the right field and row, and chroma is
decoded against the colour burst (with the PAL V-switch). Standard, polarity
and levels are detected automatically and carried from burst to burst. When the
hue cannot be trusted the frame falls back to monochrome. The next burst is
captured while the current one is decoded.

## Measured on the development setup

Pluto Rev.C (firmware v0.39, AD9361 mode) on USB 2.0, test transmitter on
5732 MHz (Raceband 3), analog NTSC, about 42 dB above the noise floor.

| | |
|---|---|
| Full sweep of all three ranges plus classification | 3.6 to 4.0 s mean over several runs, 5.7 s worst |
| 5.8 GHz range only | 2.2 s |
| Live picture rate, `quality` (20 MSPS, full frame) | 11 pictures/s |
| Live picture rate, `balanced` (14 MSPS, full frame) | 16 pictures/s |
| Live picture rate, `fast` (20 MSPS, one field) | 21 pictures/s |
| Decode time per burst | 20–40 ms |
| Repeated live scans, final code | 100 scans of all three ranges: feed reported as NTSC on R3 every time, no false video report |

Earlier, while the link was disturbed and the received signal was fading, about
one scan in fifty listed the feed as a continuous signal without video sync.
Captures saved at those moments showed two effects of a deep multipath fade
(the envelope dipping below the detection level, and clicks spoiling the sync
pulse's shape); the classifier now accepts a feed in that state when line sync
is strong and exact in every part of the capture.

The picture rates are for the viewing pipeline as the desktop application runs
it. `run` is slower (about 11 to 13 frames/s in every mode) because it writes a
PNG for each picture inside the same loop.

## Known limits

- The picture rate is set by the USB 2.0 link, not by the decoder. Bursts are
  not contiguous, so motion is sampled rather than continuous, and there is no
  audio (the 6.0/6.5 MHz subcarriers are ignored).
- PAL has only been verified against synthetic signals; no PAL transmitter was
  available.
- The digital-video class is a heuristic that has never met a real digital link.
  A saturated Wi-Fi link could be labelled "probable digital video link".
- Strong multipath is detected (the frame is flagged and may drop to monochrome)
  but not corrected. On NTSC it also shifts the hue of some pictures while
  people or the transmitter are moving; on a steady link the hue is steady.
- Luminance and chrominance are separated with a notch, not a comb filter, so
  fine detail such as overlay text shows slight cross-colour.
- A feed whose sync cannot be confirmed at the moment of the scan (a fade
  deeper than the classifier allows for, an interrupted camera) is listed as a
  continuous signal rather than as video; rescan to pick it up.
- Narrowband carriers and signals under 0.7 MHz are not listed.
- One receive chain: the picture pauses during a rescan.

## Layout

```
fpvscan/
  radio.py      Pluto burst receiver (receive only), recordings, replay
  scan.py       sweep and stitched spectrum, one-call scan()
  detect.py     candidates from a spectrum
  classify.py   retune, confirm, classify
  probe.py      line-rate sync test for analog video
  demod/        FM composite video to pictures (NTSC, PAL, colour)
  synth/        synthetic signals and a simulated radio (--sim)
  session.py    scan/view state shared by the front ends
  cli.py        command line; report.py: table, JSON, spectrum PNG
  gui.py        desktop application
tests/          run with: PYTHONPATH=. .venv/bin/python -m pytest
```

The tests need no hardware. They run the whole pipeline on the simulated
radio, whose signal generator was written independently of the decoder and the
scanner. Where real captures are present (`tests/data/`, and a dataset under
`recordings/`) they run on those too, and skip where they are not.
