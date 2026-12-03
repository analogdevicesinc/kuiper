# Troubleshooting

Every problem met while building the project, by symptom. Entries marked
*(seen)* happened in the original build and the fix was verified; entries
marked *(expected)* are the documented cause of a check that can fail on
another machine but did not fail on ours.

## Contents

- Setup: Pluto not found · Pluto tunes only to 3.8 GHz · pip refuses to install · pylibiio · A newer package breaks something · git commit fails
- Radio: Short or failed captures · Signal shows up at the wrong frequency · Changing the gain has no effect · Ghost signals beside a strong one · Clipped captures · Gain reads wrong after changing band · Other IIO devices are being contacted · USB streaming not used
- Signal: No line sync in a capture · Scan misses the feed · False video reports · A second analog feed appears
- Picture and speed: Picture · Low picture rate
- Application: Tests fail or are skipped · Replay finds nothing · GUI · Exit status looks wrong

---

## Setup

### Pluto not found *(expected)*

`find_pluto.sh` prints `no Pluto reachable`.

- Check the cable and that the Pluto's LED is on. `lsusb | grep 0456:b673`
  shows whether the machine sees it at all.
- The Pluto presents a USB network interface; its factory address is
  `192.168.2.1`. If the owner changed it (in `config.txt` on the Pluto's
  mass-storage drive), pass that address: `find_pluto.sh ip:<address>`.
- If only the USB line is found, use that URI everywhere (`--uri usb:x.y.z`).
  The address changes when the Pluto is replugged. Sweeps are slower over
  `usb:` (about 80 ms per hop instead of about 45).
- If `iio_info -S usb` shows nothing but `lsusb` does, the user lacks
  permission on the USB device: libiio ships a udev rule
  (for example `/lib/udev/rules.d/90-libiio0.rules`) that grants it to the
  `plugdev` group. Fixing that needs the machine owner's sudo.
- Do not fall back to `iio_info -s`. See "Other IIO devices are being contacted".

### Pluto tunes only to 3.8 GHz *(expected; not done in the original build)*

`find_pluto.sh` reports an RX LO range ending at 3800000000. A stock Pluto is
configured as an AD9363 (325–3800 MHz) and cannot reach the 5.8 GHz band.
Analog Devices documents how to switch it to the AD9361 range (70–6000 MHz)
in the Pluto wiki ("Customizing the Pluto configuration" / "Updating to the
AD9364"); it is done over SSH with the device's root password and survives
reboots. That is a persistent change to someone's hardware: ask the owner, and
follow ADI's page rather than this file, because the development unit already
had the wide range and the procedure was never run here. Until then the
1.2 and 2.4 GHz ranges work: `--band 2.4G --band 1.2G`.

### pip refuses to install *(seen)*

`error: externally-managed-environment`. The system Python is locked by the
distribution. Never use `--break-system-packages`; create the virtual
environment (`python3 -m venv .venv`) and use `.venv/bin/pip`. If `venv` is
missing, the package is `python3-venv` (owner's sudo).

### pylibiio *(seen)*

Symptoms: `ImportError`/`AttributeError` on `import iio`, or missing symbols
such as `iio_create_scan_context`. The newest `pylibiio` on PyPI is 1.0, for
the libiio 1.0 API; the distribution ships libiio 0.26. `requirements.txt`
pins `pylibiio==0.25`. If the machine has libiio 1.x instead, the radio layer
(`fpvscan/radio.py` and `scripts/bringup/_pluto.py`) needs porting to the new
binding; nothing else touches libiio.

`OSError: libiio.so.0: cannot open shared object file`: the C library is not
installed (`libiio0`).

### A newer package breaks something *(expected)*

`requirements.txt` leaves most versions open. If a test or the GUI fails after
installing much newer releases, install the exact set that was verified:

```bash
.venv/bin/pip install -r requirements-lock.txt
```

If a pinned version has no wheel for your Python, keep the open versions and
investigate the failing test instead.

### git commit fails *(seen)*

`Author identity unknown` / `Please tell me who you are`. No git identity is
configured. Ask the owner for the name and e-mail to use and set them for this
repository only:

```bash
git config user.name "<name>"
git config user.email "<e-mail>"
```

Do not invent an identity. If nobody can answer, skip the commits; nothing
else depends on them.

---

## Radio

### Short or failed captures *(seen)*

- `refill` returning 0 samples with no error happened in about 4 of 600
  captures over `ip:` and never over `usb:`. `PlutoSource.capture` retries
  three times; the bring-up scripts do the same. If it happens constantly,
  the USB cable or hub is suspect.
- `Device or resource busy` when creating a buffer: another process holds a
  buffer on the Pluto (a second copy of the application, `iio_readdev`, GNU
  Radio). Only one receive buffer can exist at a time. Find and stop it:
  `pgrep -af "fpvscan|iio_readdev|gnuradio"`.
- `Connection timed out` opening `ip:...`: wrong address, or the USB network
  interface is down (`ip -br addr` should show an interface in 192.168.2.0/24).

### Signal shows up at the wrong frequency *(seen)*

The first sweep reported the feed 40 MHz above where it really was, and a
capture "on" it showed only noise. Cause: after writing a new LO frequency,
the buffers the kernel had already queued still held samples from the previous
hop, so every hop was labelled with data from an earlier one. Reading two
buffers and keeping the second was not enough. Fix: destroy the buffer and
create a new one after every retune (`fresh=True` in `PlutoSource.capture`,
`grab()` in the bring-up scripts). If you write new capture code, do the same.

### Changing the gain has no effect *(seen)*

Same cause as above: the samples you are looking at were taken before the
gain write. Recreate the buffer after the write.

### Ghost signals beside a strong one *(seen)*

A strong feed appears again, 20 dB or more weaker, one hop away (for example
at 5828–5830 MHz with the real signal at 5732–5770). At 61.44 MSPS a signal
just outside the Nyquist band folds back through the analog filter's skirt.
The scanner retunes onto every candidate before reporting it, and ghosts are
gone on retune. With the bring-up scripts, confirm a candidate with
`03_capture.py` before trusting it.

### Clipped captures *(seen)*

`CLIPPED` in a capture line, or `Capture.clipped`. Auto-ranging measures a
short snapshot; in a quiet band it settles on maximum gain, and the next Wi-Fi
burst overloads the ADC. For a continuous feed it does not happen. For bursty
signals pass a lower manual gain (`--gain 40`). A test transmitter on the same
desk can also clip at high gain: the gain sweep in `03_capture.py` shows where.

### Gain reads wrong after changing band *(seen)*

A capture reported 73 dB of gain while the hardware was at 62 dB. The AD936x
switches gain tables when the LO crosses 1.3 or 4 GHz and silently clamps the
gain. `PlutoSource` rewrites and reads back the gain after every LO change. If
you bypass it, read `hardwaregain` back yourself.

### Other IIO devices are being contacted *(seen)*

libiio's context scan with no backend given (`iio_info -s`, pylibiio's
`iio.scan_contexts()`) also scans the network, and for each IIO device it
finds it opens a connection to read its name. On a lab network that touches
other people's instruments. The project enumerates only the USB bus
(`iio_info -S usb`; `PlutoSource._find_usb_twin`) and opens only the URI it
was given. To verify, trace the connections (SKILL.md step 10): only the
Pluto's address may appear. If another address appears, search your code for
`scan_contexts` and for `iio_info -s`.

### USB streaming not used *(expected)*

The source line says `ADALM-Pluto at ip:...` with no `(video streamed over
usb:...)`. The same Pluto was not found on the local USB bus, or opening it
failed (permissions, see "Pluto not found"). Everything works over `ip:`
alone; the picture rate is about two thirds of what USB gives.

---

## Signal

### No line sync in a capture *(seen)*

`04_analyse.py` or `06_record_dataset.py` says the capture is not video.

- The transmitter is off or on another channel: rerun `02_rough_sweep.py`.
- The capture is on a ghost or on a non-video signal: try the next candidate.
- The receiver is more than about 4 MHz below the carrier: the sync tips sit
  3 MHz under it and fall outside the capture. Use the channel's nominal
  frequency.
- The gain is so low that the signal is under the ADC's quantisation noise
  (amplitude under about 20 counts): let the script choose the gain.
- The radio still has settings from an earlier session. A powered-down RX LO
  or a narrow RF bandwidth gives noise at any frequency. The scripts and
  `PlutoSource` set everything explicitly; hand-written code must too.
- It really is something else. A continuous, constant-envelope signal with no
  sync is not video.

### Scan misses the feed *(seen)*

The feed is listed as "Continuous signal ..." or not at all. `08_soak.py`
captures raw samples the moment a scan misses and prints which case it is.

- **"NO CARRIER there"** (no nearby detection; the capture is at maximum gain
  with a few tens of counts and envelope std/mean about 0.52, the signature of
  noise): the transmitter was off, restarting or on another channel. Seen when
  a drone was power-cycled in the middle of a soak: 17 consecutive misses, and
  the last capture decoded to the flight controller's start-up screen. This is
  not a scanner fault. Confirm the feed is back with `07_fps.py` and run the
  soak again.
- **"a carrier is there but without video sync"** (a continuous signal is
  listed at the feed's frequency): the link was in a deep frequency-selective
  fade, typically because someone or something moved near the transmitter. Two
  mechanisms were found from captures saved at such moments, and the classifier
  now handles both: the envelope dips so far that the signal looks off part of
  the time (accepted down to 60 % duty when line sync is strong in every
  probe), and FM clicks on the sync tips spoil the sync pulse's shape (accepted
  when the baseband repeats strongly at exactly the line rate in the whole
  capture and both halves). Before those two rules about 1 scan in 50 missed
  on a disturbed link; after them 100 of 100 found the feed. A fade deeper
  still can defeat them: rescan.
- To look at a saved capture:
  `PYTHONPATH=. .venv/bin/python -m fpvscan.demod recordings/miss_<n> --out out/miss`.
  It writes a PNG when there is a picture and prints
  `no picture (no line sync)` when there is none, which is the expected answer
  for a capture without a carrier. A capture that gives a picture after a scan
  that missed means the scan-time conditions were worse than a moment later.
- The evidence the classifier had is printed on a miss (`sync_score`,
  `sync_votes`, `sync_pulse_seen`, duty, envelope). Keep it: that line, with
  the saved capture, is what makes a miss explainable.
- If it misses often on a steady link: check for clipping, and check the feed
  with `07_fps.py` (if viewing locks, the signal is fine and the scan is at fault).

### False video reports *(seen during development, none in the final code)*

Something that is not a feed is labelled analog video. During development,
clipped 2.4 GHz traffic scored 0.29 on line-rate periodicity against a 0.35
threshold, which was too close; the decision now also requires a compact sync
pulse, an accurate line rate and agreement between halves of the capture. If
it happens, save the capture (`./fpvscan.sh record --freq <MHz>`), add it as a
test case, and strengthen the evidence in `fpvscan/probe.py` rather than
moving the threshold.

### A second analog feed appears *(seen)*

The soak script reports analog video at another frequency. In the original
build that was real: a second transmitter had been switched on. Check with
`./fpvscan.sh run --freq <MHz> --frames 2` and look at the frames before
calling it a false report.

---

## Picture and speed

### Picture *(seen)*

- **Monochrome with sparkles at dark edges, `colour=False`:** frequency-
  selective multipath notched the sync-tip region; the decoder flags the frame
  and drops colour because the hue is wrong. Move the antenna.
- **Torn or rolling picture from your own decoder code:** you are slicing at
  individual sync pulses. Track line timing across the whole burst.
- **Combed edges on moving objects:** interlaced fields woven together; use the
  `fast` mode (one field per picture).
- **Faint ringing or colour fringes on overlay text:** the notch filter used to
  separate colour from brightness. Known limit.
- **No picture below about 6 dB carrier-to-noise:** FM threshold. The decoder
  returns an unlocked frame at 4 dB and nothing at 2 dB by design.
- **Colours shift on some pictures (a yellow-green or purple cast) while the
  status says Colour:** hue error from multipath. NTSC carries hue as the phase
  of the colour subcarrier relative to a reference burst; a frequency-selective
  channel delays the burst and the picture's colour differently, which rotates
  the hue. `09_colour_watch.py` measures it: on a steady link the hue stayed
  within 15 degrees, and every jump coincided with ripple on the received
  envelope (std/mean 0.2 to 0.6 against 0.05 to 0.1 when steady), which is what
  moving people or a moving transmitter produce. It is not corrected. Keep the
  antenna and the transmitter still, or switch Colour off for a stable
  monochrome picture. Mostly-white pictures full of black speckle are the same
  thing taken further: a deep notch inside the signal.

### Low picture rate *(seen)*

- About 7 instead of 11 pictures/s: capture and decode are running one after
  the other. `Session.view_step` starts the next capture before decoding.
- `run` shows 9–13 frames/s in every mode: it writes a PNG per picture inside
  the loop. `07_fps.py` measures the pipeline without file writes.
- `07_fps.py` shows about 9 in quality mode: no `--standard` was given, so the
  bursts are sized for PAL.
- About two thirds of the expected rate: streaming is going over `ip:` (see
  "USB streaming not used").

---

## Application

### Tests fail or are skipped *(seen)*

- 33 tests skip without the original site's captures (`tests/data/` and
  recordings named after its transmitter). That is intended: those captures
  show the original camera's surroundings and are not shipped. Seven more
  (`tests/test_site_recordings.py`) skip until step 5 has recorded your own
  dataset, and then run against it.
- `ModuleNotFoundError: fpvscan`: run pytest from the project root with
  `PYTHONPATH=.`.
- `ModuleNotFoundError` for a part of the package: that stage is not installed
  yet; the stages must go in the order of SKILL.md.
- The GUI tests select Qt's offscreen platform themselves, so they need no
  display. A Qt platform error there means the PyQt6 installation is broken:
  reinstall it from `requirements-lock.txt`.

### Replay finds nothing *(seen)*

`./fpvscan.sh run --replay recordings/x` prints `No signals detected`. A
recording made with `record` holds one frequency at the viewing rate, while a
scan asks for 61.44 MSPS hops. Replay it with `--freq <MHz>`. To replay a
whole scan, record the sweep itself:
`PYTHONPATH=. .venv/bin/python -m fpvscan.scan --record <dir>`, then
`--replay <dir>`.

### GUI *(seen)*

- **No way to screenshot the desktop** (GNOME on Wayland has no command-line
  tool): use the application's own `--screenshot PNG --after N`.
- **Nothing to look at on a headless machine:** `QT_QPA_PLATFORM=offscreen`
  with `--screenshot`.
- **`Radio error` with a Retry button:** the message says what failed; the
  usual causes are under "Pluto not found" and "Short or failed captures".
- **The detections list is greyed out:** a scan is running; selection resumes
  when it ends.
- **The simulated picture races** in your own code: create
  `SimRadio(..., realtime=True)` for anything a person watches.

### Exit status looks wrong *(seen)*

`./fpvscan.sh run ... | tail` reports the status of `tail`, not of the run.
Use `${PIPESTATUS[0]}`, or do not pipe.
