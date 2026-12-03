# Brief: FPV drone video scanner and demodulator on ADALM-Pluto

<!-- Template. Replace every [[double-bracketed]] part with what steps 1-4 of SKILL.md
     found on your machine (check_env.sh prints the machine facts), delete this comment,
     and save the result as PROMPT.md in the project root. The agent briefs in this folder
     refer to it. When you are done, `grep -c '\[\[' PROMPT.md` must print 0. -->

I want you to build an application that uses the ADALM-Pluto SDR connected to this machine to scan the bands FPV drones use for video, detect the video downlinks that are on the air, and demodulate them into a live picture.

[[If a test transmitter is on the air: A test transmitter is sending a video feed nearby, so you have a real signal to develop against. Finding and identifying it unaided is what the application is for, and it is the end-to-end test of your work.]] The application has to be general: it should find any feed in the bands it scans, with nothing hard-coded to one transmitter.

Work in [[the project directory]]. Make reasonable decisions, note them, and keep going. The one point where I want you to stop and ask is described under "Scope and limits".

## What the application does

1. **Scan.** Step the receiver across the configured frequency ranges (each step is a hop) and build one stitched spectrum. Almost all analog FPV video is in the 5.8 GHz band, and 5325–5975 MHz covers the channel table below, so that range comes first. Also offer the older analog video bands near 1.2/1.3 GHz (about 1040–1400 MHz) and 2.4 GHz (about 2360–2520 MHz), and include them in the default sweep if a full pass stays quick. The ranges are configurable.
2. **Detect and classify.** For each signal, report centre frequency, nearest FPV channel name, occupied bandwidth, power, SNR, and a class: analog FM video (identified as PAL or NTSC), probable digital video link, or not video (Wi-Fi and everything else).
3. **Demodulate.** For analog feeds, recover the picture and show it live.
4. **Present.** A desktop GUI with the scan spectrum, the list of detections, and live video from the selected feed; when nothing is selected it picks the strongest analog feed itself. Alongside it, a headless command-line mode that runs the same pipeline and writes detections as JSON and decoded frames as PNG.

The Pluto has one receive chain, so scanning and viewing compete for it. Decide how they share it and make the current state obvious in the UI.

## Scope and limits

Analog FPV video is composite video (PAL or NTSC) frequency-modulated onto the carrier, unencrypted. That is what gets demodulated to a picture. Digital HD links (DJI, Walksnail, HDZero, OpenIPC) are proprietary and mostly encrypted: detect and label them, and don't try to decode or decrypt them. If the test transmission turns out not to be analog composite video, finish the scan, detect and classify side, then stop and tell me what the signal is and what you'd propose before building a decoder for it.

The application is receive-only. Never write a TX attribute or send samples to the transmit path. Don't reflash or reboot the Pluto or change its persistent configuration.

Open only the Pluto, by an explicit URI. Never let libiio choose a device and never scan the network for IIO devices: libiio's network scan opens a connection to every IIO device it finds. [[Other IIO devices on this network that must not be touched. Ask the owner; never find out by scanning. Write "none named by the owner" if nobody can say.]]

Put Python dependencies in a virtual environment inside the project. If a system package is really needed, tell me which one and why, and carry on with whatever doesn't depend on it.

## The machine and the radio

Checked on [[date]]:

- The Pluto is at [[URI]] ([[hardware revision]], firmware [[version]]).
- RX LO range [[from frequency_available]]; RF bandwidth up to 56 MHz; sample rate 2.083 to 61.44 MSPS.
- The radio holds settings from earlier sessions. Set every parameter you depend on explicitly, including powering the RX LO up.
- [[OS and version]], Python [[version]], [[CPU cores]], [[RAM]], [[desktop session or none]].
- libiio [[version]] with `iio_info` and `iio_attr`. `pylibiio` must be a 0.x release (0.25) to match libiio 0.x; the 1.0 release on PyPI targets the libiio 1.0 API.
- Measured link throughput: [[MB/s over ip, MB/s over usb]]; retune plus a new small buffer: [[ms over ip, ms over usb]].
- [[What the rough sweep found: frequency, channel, standard, or "no transmitter on the air".]]

FPV channel centres in MHz, for labelling detections:

```
A  5865 5845 5825 5805 5785 5765 5745 5725
B  5733 5752 5771 5790 5809 5828 5847 5866
E  5705 5685 5665 5645 5885 5905 5925 5945
F  5740 5760 5780 5800 5820 5840 5860 5880
R  5658 5695 5732 5769 5806 5843 5880 5917
L  5362 5399 5436 5473 5510 5547 5584 5621
```

## Where the difficulty is

**Bandwidth against USB throughput.** An analog FPV feed needs roughly 20 MSPS of complex samples, and the Pluto's USB 2.0 link sustains only a few MSPS. Samples inside a single IIO buffer are contiguous even at high rates, and the gaps fall between buffers, so capture one buffer long enough to hold a full frame, decode it, display it, repeat.

**Stale buffers.** After a retune or a gain change, the buffers the kernel has already queued still hold samples from the old settings. Destroy the buffer and create a new one after every tuning change.

**Wi-Fi looks like a signal.** The 5.8 GHz FPV band overlaps 5 GHz Wi-Fi. Energy detection alone reports bursty OFDM as detections. The convincing evidence for analog video is in the demodulated baseband: sync at the line rate (15.625 kHz for PAL, 15.734 kHz for NTSC). Classify something as analog video only when it passes that test.

**A stable picture.** The camera's line clock isn't locked to the Pluto's sample clock, and the signal is noisy, so cutting lines at each detected sync pulse independently gives a torn image. Track line timing across the whole capture. Detect PAL or NTSC from the measured timing, detect polarity, handle interlacing, and expect audio subcarriers near 6.0 and 6.5 MHz in the demodulated baseband.

**Front-end artifacts.** Every capture has an LO leakage spike at its centre and filter roll-off at its edges, and a strong signal just outside a hop folds back into it as a weaker ghost. Overlap the hops, keep these out of the detector, and confirm every candidate by retuning onto it. Check for ADC clipping and choose the gain deliberately.

## How to work

Find the test signal with a rough scan early, then record raw IQ captures of it to disk. Write the DSP as a library that takes IQ arrays, so the same code runs on recordings, on synthetic signals and live. Build a synthetic generator for ground truth. Look at the pictures yourself: save decoded frames as PNG and open them. Get a stable monochrome picture first, then add colour.

## What done looks like

- One command starts the application. Without being given a frequency, it scans, lists the test transmission with the right frequency, channel name and video standard, and shows its video live as a stable, recognisable picture.
- The headless mode produces the same detections as JSON and frames as PNG.
- Wi-Fi and noise are not reported as analog video.
- The automated tests pass.
- A README covers setup, how to run both modes, how the pipeline works, and its known limits.

## What to report

What was found on the air (frequency, channel, standard, measured bandwidth and SNR), the frame rate the live view achieves, what was verified and how, and what doesn't work or wasn't tested, with paths to example frames. If there is no picture, say so plainly and show what there is.
