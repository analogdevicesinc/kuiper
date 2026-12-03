# Decisions: what was chosen, why, and what was tried and dropped

Read this before changing the design. Each choice below was either measured on
the hardware or forced by a failure; the reason is given so you can tell whether
it still applies on your setup.

## Contents

1. Scope
2. Stack and layout
3. Radio layer
4. Scanner, detector, classifier
5. Video demodulator
6. Simulator
7. Application layer and GUI
8. How the work was organised
9. Tried and dropped
10. What the independent review found
11. Numbers measured on the development setup
12. Known limits

## 1. Scope

- **Only analog FM video is decoded.** Composite PAL/NTSC on an FM carrier is
  unencrypted and fully specified. Digital HD links (DJI, Walksnail, HDZero,
  OpenIPC) are proprietary and mostly encrypted; they are detected and labelled
  "probable digital video link" and nothing more.
- **Receive only.** The code never writes a transmit attribute and never
  creates a transmit buffer. One unavoidable side effect: the AD936x shares its
  sample-rate setting between receive and transmit, so setting the receive rate
  changes the transmit rate too.
- **One device, named explicitly.** The default URI is `ip:192.168.2.1` (the
  Pluto's factory address). A bare `ip:` or `usb:` is rejected because libiio
  would then choose a device itself. A device that does not identify as a Pluto
  is refused.
- **No network discovery.** See section 10, first finding.
- **No persistent changes to the Pluto.** No firmware update, no `fw_setenv`,
  no reboot. The development unit already had the AD9361 tuning range.

## 2. Stack and layout

- **Python with NumPy/SciPy** for all signal processing. Vectorised NumPy
  decodes one 36 ms burst in 20 to 40 ms, faster than the link delivers it, so
  nothing lower-level was needed.
- **pylibiio pinned to 0.25.** The newest release on PyPI (1.0) targets the
  libiio 1.0 API and does not load against the distribution's libiio 0.26.
- **PyQt6 and pyqtgraph** for the GUI, **Pillow** for PNG output. GNU Radio and
  SoapySDR were not used: not needed, and one less system dependency.
- **A virtual environment in the project.** The system Python is externally
  managed on current Ubuntu, and no root access was available.
- **Package layout:** `radio.py` (device and recordings), `probe.py` (line-sync
  test), `scan.py` / `detect.py` / `classify.py`, `demod/`, `synth/`,
  `session.py` (state shared by the front ends), `cli.py`, `report.py`,
  `plotstyle.py`, `gui.py`.
- **`types.py` is the contract.** `Capture`, `RadioSource`, `Detection`,
  `Spectrum`, `Frame`, `VideoProbe` were written first, so modules built in
  parallel would fit together. Free-form `details` dicts carry whatever a module
  wants to add without changing the contract.
- **`RadioSource` is a protocol with three implementations:** the Pluto,
  recorded captures (`ReplaySource`), and the simulator (`SimRadio`). The same
  pipeline therefore runs live, on recordings and with no hardware.

## 3. Radio layer

- **Burst capture.** A feed needs about 20 MSPS (80 MB/s of 16-bit IQ). The
  Pluto's USB 2.0 link sustained 21 MB/s over `ip:` and 32 MB/s over `usb:`.
  Samples inside one IIO buffer are contiguous at any rate up to 61.44 MSPS, so
  each capture is one buffer, long enough for a whole picture.
- **A new buffer after every retune or gain change.** The kernel keeps several
  buffers queued; after a retune they still hold samples from the old
  frequency. Reading two buffers and using the second was tried and was not
  enough. Destroying and recreating the buffer is the only reliable fix. It
  costs about 45 ms over `ip:` and 80 ms over `usb:`.
- **Sweeps over `ip:`, viewing over `usb:`.** Retuning with a new small buffer
  is faster over `ip:`; moving large buffers is 1.5 times faster over `usb:`.
  When the same Pluto (matched by serial number) is on the local USB bus, the
  control connection and `fresh=True` captures use `ip:` and `fresh=False`
  streaming uses `usb:`. If the USB path fails, streaming falls back to `ip:`.
- **Every receive setting is written explicitly at start.** The development
  unit was found with its RX LO powered down and a 1.5 MHz RF bandwidth left by
  an earlier session; either one silently ruins a capture.
- **Manual gain with auto-ranging**, not the chip's AGC. A short capture is
  measured and the gain set so the peak sits near -12 dBFS. AGC misbehaves on
  bursty Wi-Fi during a sweep and its mid-buffer gain steps add nothing for FM.
- **The gain is rewritten and read back after every LO change.** The AD936x
  switches gain tables at 1.3 and 4 GHz; a gain of 73 dB requested below 4 GHz
  became 62 dB above it while the software still believed 73.
- **Short buffers are retried.** About 4 in 600 captures over `ip:` came back
  empty with no error. Three attempts, then a clear exception. A buffer that
  failed is never reused.

## 4. Scanner, detector, classifier

- **Sweep at 61.44 MSPS with 56 MHz bandwidth, overlapping hops.** Hop edges
  (filter roll-off) and the centre of each hop (LO leakage) are discarded.
  Power is referred to a common gain (dBFS minus receiver gain) so hops taken
  at different gains stitch.
- **Default ranges:** 5325–5975 MHz first, then 2360–2520 and 1040–1400 MHz. A
  full pass with classification takes about 4 s (more when many 2.4 GHz
  candidates need a retune), so all three are on by default.
- **Every candidate is confirmed by retuning onto it.** A strong signal just
  outside a hop's Nyquist band folds back through the filter skirt and shows up
  as a weaker ghost in the neighbouring hop. Ghosts vanish on retune.
- **Analog video is identified by line sync, not by strength.** The
  FM-demodulated baseband must repeat at 15 734 Hz (NTSC) or 15 625 Hz (PAL),
  with one compact sync pulse per line, an accurate line rate, and agreement
  between the whole capture and each of its halves. A line-rate autocorrelation
  score alone was too weak: clipped 2.4 GHz traffic scored 0.29 against a 0.35
  threshold.
- **Two exceptions for a feed in a deep multipath fade**, each added after
  captures saved at the moment of a missed scan showed the mechanism. Video is
  "always on", so signals under 90 % duty are normally not considered; but a
  fade makes the envelope dip with the picture, so duty down to 60 % is
  accepted when all three probes show strong sync. And when FM clicks on the
  sync tips spoil the sync pulse's shape, strong periodicity (score 0.5 or
  more) at exactly the line rate in all three probes is accepted instead.
  Recorded Wi-Fi, Bluetooth and noise never exceeded 0.15 on that score.
- **The reported frequency is the carrier's nominal centre**, taken from the
  mean instantaneous frequency. FM video spectra are lopsided; the spectral
  peak sat 0.6 MHz off.
- **SNR is quoted against the noise of the capture that measured the power**,
  not the sweep hop's floor, which can be far off when a strong neighbour
  forced that hop's gain down.
- **"Probable digital video link"** means continuous, at least 4 MHz wide,
  noise-like and flat-topped in the sweep and in two captures. No real digital
  link was available, so the label says "probable" and confidence is capped at
  0.6.
- **Narrow carriers and signals under 0.7 MHz are not listed.** The development
  site had a forest of narrow carriers at 5754–5827 MHz that would have swamped
  the list.
- **Nearest channel wins**; where two channel names coincide (R7 and F8 at
  5880 MHz) the more common band is preferred.
- **The strongest feed is chosen by received power**, which unlike SNR does not
  depend on what else shared the capture.

## 5. Video demodulator

- **Line timing is tracked across the whole burst**, not taken from each sync
  pulse. The camera's line clock is not locked to the receiver's sample clock
  and the signal is noisy; per-pulse slicing tears the picture.
- **Timing is re-acquired in every burst** because bursts are not contiguous;
  standard, polarity and levels are carried from burst to burst.
- **Output is 640x480 (NTSC) or 768x576 (PAL), RGB, 4:3.**
- **Colour is decoded against the burst** (PAL with the V-axis switch). When
  the hue cannot be trusted the frame falls back to monochrome and says so.
- **Luminance and chrominance are separated with a notch**, not a comb filter:
  simpler and good enough; the cost is slight cross-colour on fine detail.
- **No pre-emphasis correction**: the transmitter observed did not use it.
- **Three viewer modes**, chosen by resampling real recordings: the picture was
  nearly identical down to 12 MSPS, softer at 10, and colour broke at 8.

  | Mode | Capture | Pictures/s measured (NTSC) |
  |---|---|---|
  | quality | 20 MSPS, full interlaced frame | 11 |
  | balanced | 14 MSPS, full frame | 16 |
  | fast | 20 MSPS, one field, rows interpolated | 21 |

## 6. Simulator

- **Written independently of the decoder and the scanner**, from the video
  standards. Agreement between them is therefore a real cross-check: decoded
  pictures matched the transmitted ones to a median error of 0–1 in 255.
- **It models the receiver, not just the signals:** noise floor, gain,
  clipping, roll-off, LO leakage, and aliases of strong out-of-band emitters,
  so the scanner faces the same traps as on the air.
- **It doubles as the `--sim` mode**, so the GUI and command line can be
  developed and demonstrated with no hardware.

## 7. Application layer and GUI

- **One receive chain, one state at a time.** `Session` either scans or views;
  the GUI shows which (connecting, scanning, viewing, idle, radio error). The
  picture pauses during a rescan.
- **The next burst is captured while the current one is decoded.** Doing them
  in sequence gave about 7 pictures/s; overlapping them gave 11, the link's
  limit.
- **Headless `run` writes the scan results before decoding starts**, so a
  failure while viewing cannot lose them.
- **Exit status of `run`:** 0 when a feed was found and every feed gave a
  picture, 2 when none was found or one gave no picture, 1 on an error.
- **All radio work in the GUI runs on a plain Python daemon thread**, not a
  QThread, so a hung libiio call cannot hold the window open.
- **`--screenshot PNG --after N`** exists so the window can be verified by an
  agent or in CI with `QT_QPA_PLATFORM=offscreen`.
- **Colours follow signal class** and come from one token file
  (`plotstyle.py`): one hue for the spectrum trace, one for analog video, one
  for digital links, grey for everything else; text always in text colours with
  a coloured dot beside it.

## 8. How the work was organised

1. One session inspected the machine, wrote the brief, brought up the radio,
   found and identified the signal, wrote the foundation and recorded a dataset.
2. Three agents then worked in parallel, each owning its own files: the
   demodulator and the simulator from recordings only, the scanner with
   exclusive use of the radio. Nobody but the integrator ran git.
3. Meanwhile the integrator wrote the session logic, command line and reports
   against the agreed interfaces.
4. After integration and a live headless run, a fourth agent built the GUI
   against the simulation; the integrator ran the live GUI test.
5. A fifth, fresh agent that had seen none of the work did a read-only review.
6. Fixes, regression tests, repeated live scans, documentation.

What made the parallel phase work: the typed contract written first, strict
file ownership, one owner of the radio, real recordings made before the split,
and a requirement that every agent look at its own pictures.

## 9. Tried and dropped

- **Reading two buffers after a retune instead of recreating the buffer.** The
  first sweep labelled the feed 40 MHz too high, and a gain sweep appeared to
  have no effect, because the data lagged the settings.
- **`iio.scan_contexts()` / `iio_info -s` to find the Pluto's USB address.**
  It works, but it also opens every IIO device on the network. Replaced by a
  USB-only enumeration.
- **Auto-ranging the gain on every sweep hop.** In a quiet band it picks
  maximum gain and the next Wi-Fi burst clips. The sweep uses a deliberate
  gain per band and backs off when a hop clips.
- **Capture then decode in sequence.** 7 pictures/s instead of 11.
- **A constant-modulus equaliser against multipath** in the decoder. It
  restored brightness on a distorted capture but not hue, cost 200–300 ms per
  burst and diverged with longer filters. Multipath is detected and flagged,
  not corrected.
- **One process-wide USB backend.** Viewing was fast but sweeps took 2.5 s
  instead of 1.5 s; the split between `ip:` and `usb:` replaced it.
- **SNR referenced to the sweep's noise floor.** Gave 10 dB instead of 41 dB
  for the same feed when the scan range was narrow.
- **Direct labels on every detection in the spectrum picture.** Collided and
  were unreadable among narrow carriers; only video feeds are labelled, the
  table lists the rest.
- **Treating "always on" and "one clean sync pulse" as hard requirements.**
  On a disturbed link about 1 scan in 50 then listed the feed as an
  unclassified continuous signal. See section 4.
- **Shipping real captures as test fixtures.** They show the room the camera
  was in and other people's radio traffic, so they are not part of this skill;
  the tests that need them skip.

## 10. What the independent review found

All of these are fixed in the reference implementation and covered by tests.

1. The USB lookup used libiio's all-backend scan, which opens a context on
   every IIO device advertised on the network. Now only the USB bus is
   enumerated, and the opened device's serial number is re-checked.
2. `run` wrote `detections.json` only after decoding, so a viewing failure lost
   the scan results.
3. SNR was referenced to the sweep hop's floor (see section 4).
4. The three-way sync vote was really two: the "whole capture" probe was
   truncated to the first half.
5. `--freq` wrote "analog video" into the JSON even when nothing decoded.
6. README claims that the artefacts did not support (picture rates measured
   without file writes, what `--replay` can replay, the exit status).
7. Sweep stitching assumed the reported sample rate was exact; one hertz off
   dropped or duplicated a bin at every hop boundary.
8. `ReplaySource` folded out-of-band signals back in when re-centring, and
   returned short bursts from short recordings.
9. The channel tie-break could override the nearer channel.
10. The radio was opened before the arguments were validated.

Also fixed from its suspicions: a failed buffer was kept and reused; `close()`
did not release the connections; a USB streaming failure never fell back to
`ip:`; a bare `ip:` let libiio pick a host.

## 11. Numbers measured on the development setup

Pluto Rev.C, firmware v0.39, AD9361 tuning range, USB 2.0; Ubuntu 26.04,
Python 3.14, 16 cores. Test transmitter: analog NTSC on 5732 MHz (Raceband 3).

| Quantity | Value |
|---|---|
| Link throughput | 21 MB/s over ip, 32 MB/s over usb |
| Retune plus a new small buffer | 43 to 51 ms over ip, 80 ms over usb |
| Full scan, three ranges, with classification | 3.6 to 4.0 s mean over several runs, 5.7 s worst |
| 5.8 GHz range only | 2.2 s |
| Decode time per burst | 20–40 ms |
| Picture rate, quality / balanced / fast | 11 / 16 / 21 per second |
| Feed's line rate | 15 734.8 Hz |
| Sync tip to peak white | about 5.3 MHz |
| 99 % power bandwidth | 5.5–7 MHz, varying with the picture |
| SNR | 35–43 dB |
| Repeated live scans, before the two fade rules | feed found in 208 of 210, no false video report |
| Repeated live scans, final code, all three ranges | feed found in 100 of 100, no false video report |
| Hue steadiness (NTSC) | within 15 degrees on a steady link; jumps of 20 to 40 degrees while the envelope ripples |
| Tests | 214 with the site's captures; 181 pass and 33 skip with only a dataset from step 5; 174 and 40 with none |

## 12. Known limits

- The picture rate is set by USB 2.0. Bursts are not contiguous, and there is
  no audio.
- PAL was verified only against synthetic signals.
- The digital-video class has never met a real digital link.
- Strong multipath is flagged, not corrected. Its visible effects are hue
  shifts on NTSC, loss of colour, and in a deep notch a speckled picture. A
  fade deeper than the classifier's two exceptions allow still lists the feed
  as a continuous signal for that scan.
- An equaliser derived from the received envelope (the transmitted envelope is
  constant, so the envelope against instantaneous frequency is the channel's
  amplitude response) is the natural next step against multipath. It was not
  attempted.
- The GUI was verified through screenshots and programmatic clicks, not by a
  person using the mouse.
- Extending a stock Pluto's tuning range to 6 GHz was not done in this build
  (the unit already had it), so that procedure is not verified here.
