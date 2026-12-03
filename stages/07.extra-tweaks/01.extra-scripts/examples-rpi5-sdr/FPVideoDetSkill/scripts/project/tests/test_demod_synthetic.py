"""Decoder tests against synthetic FM composite video.

The encoder in this file is deliberately small and written from the broadcast
timing tables (line and half-line numbering, burst phase, U/V axes), not from
the decoder's code, so that the two can disagree. It exists because there is
no PAL transmitter to test against.
"""
from __future__ import annotations

import numpy as np
import pytest

from fpvscan.demod import VideoDecoder, recommended_capture
from fpvscan.types import Capture

FS = 20e6

# name: line rate, lines, subcarrier, sync level, burst start/cycles/amplitude, active start/length (us), rows, cols
SPECS = {
    "NTSC": dict(fh=15734.2657, lines=525, fsc=227.5 * 15734.2657, sync=-40.0, burst_start=5.3,
                 burst_cycles=9, burst_amp=20.0, act0=9.4, act=52.66, rows=480, cols=640),
    "PAL": dict(fh=15625.0, lines=625, fsc=283.75 * 15625.0 + 25.0, sync=-300.0 / 7.0, burst_start=5.6,
                burst_cycles=10, burst_amp=150.0 / 7.0, act0=10.5, act=52.0, rows=576, cols=768),
}

BAR_RGB = np.array([[1, 1, 1], [1, 1, 0], [0, 1, 1], [0, 1, 0], [1, 0, 1], [1, 0, 0], [0, 0, 1], [0, 0, 0]],
                   dtype=np.float64) * 0.75


def pattern_image(rows: int, cols: int) -> np.ndarray:
    """Colour bars on top, a vertical sawtooth strip, a grey ramp and two markers."""
    img = np.zeros((rows, cols, 3))
    bar = (np.arange(cols) * 8 // cols)
    img[: int(rows * 0.6)] = BAR_RGB[bar][None, :, :]
    # horizontal grey ramp
    img[int(rows * 0.6): int(rows * 0.8)] = (np.arange(cols) / (cols - 1))[None, :, None] * 0.9
    # bottom band: mid grey with a white block on the left and a red block on the right
    img[int(rows * 0.8):] = 0.3
    img[int(rows * 0.85): int(rows * 0.95), int(cols * 0.05): int(cols * 0.2)] = 0.95
    img[int(rows * 0.85): int(rows * 0.95), int(cols * 0.8): int(cols * 0.95)] = (0.8, 0.1, 0.1)
    # vertical sawtooth strip (period 32 rows): shows any error in field order or row placement
    saw = ((np.arange(rows) % 32) / 32.0) * 0.8 + 0.1
    img[:, int(cols * 0.46): int(cols * 0.54)] = saw[:, None, None]
    return img


def _blur_rows(a: np.ndarray, sigma: float) -> np.ndarray:
    k = np.arange(-int(4 * sigma) - 1, int(4 * sigma) + 2)
    w = np.exp(-0.5 * (k / sigma) ** 2)
    w /= w.sum()
    pad = np.pad(a, ((0, 0), (len(k) // 2, len(k) // 2)), mode="edge")
    out = np.zeros_like(a)
    for i, wi in enumerate(w):
        out += wi * pad[:, i:i + a.shape[1]]
    return out


def composite(img: np.ndarray, standard: str, fs: float, n: int, t0: float = 0.0,
              colour: bool = True, interlaced: bool = True, setup: float = 0.0) -> np.ndarray:
    """Composite video in IRE-like units (blank 0, white 100) sampled at fs."""
    sp = SPECS[standard]
    T = 1.0 / sp["fh"]
    lines = sp["lines"]
    rows, cols = sp["rows"], sp["cols"]
    if standard == "NTSC":
        eq = set(range(0, 6)) | set(range(12, 18)) | set(range(525, 531)) | set(range(537, 543))
        broad = set(range(6, 12)) | set(range(531, 537))
        first = (23, 286)            # line (1-based) carrying picture row 0 / row 1
    else:
        eq = set(range(1245, 1250)) | set(range(5, 10)) | set(range(620, 625)) | set(range(630, 635))
        broad = set(range(0, 5)) | set(range(625, 630))
        first = (23, 336)
    nh = 2 * lines
    frame_t = lines * T
    if not interlaced:
        # Progressive source (many small cameras): every field has a whole
        # number of lines and looks like field 1.
        lines_f = lines // 2
        nh = 2 * lines_f
        frame_t = lines_f * T
        if standard == "NTSC":
            eq = set(range(0, 6)) | set(range(12, 18))
            broad = set(range(6, 12))
        else:
            eq = set(range(nh - 5, nh)) | set(range(5, 10))
            broad = set(range(0, 5))
    is_eq = np.zeros(nh, bool)
    is_eq[sorted(eq)] = True
    is_broad = np.zeros(nh, bool)
    is_broad[sorted(broad)] = True

    row_of_line = np.full(nh // 2, -1)
    half_rows = rows // 2
    row_of_line[first[0] - 1 + np.arange(half_rows)] = 2 * np.arange(half_rows)
    if interlaced:
        row_of_line[first[1] - 1 + np.arange(half_rows)] = 2 * np.arange(half_rows) + 1

    y = 0.299 * img[..., 0] + 0.587 * img[..., 1] + 0.114 * img[..., 2]
    u = _blur_rows(0.492 * (img[..., 2] - y), 3.0)
    v = _blur_rows(0.877 * (img[..., 0] - y), 3.0)
    y = _blur_rows(y, 1.0)

    t = t0 + np.arange(n) / fs
    p = np.mod(t, frame_t)
    h = np.minimum((p / (T / 2)).astype(np.int64), nh - 1)
    ln = h // 2
    tau = p - ln * T
    tau_h = p - h * (T / 2)
    us = 1e-6

    out = np.zeros(n)
    sync_low = np.where(is_eq[h], tau_h < 2.3 * us,
                        np.where(is_broad[h], tau_h < T / 2 - 4.7 * us,
                                 (h % 2 == 0) & (tau_h < 4.7 * us)))
    out[sync_low] = sp["sync"]

    wt = 2 * np.pi * sp["fsc"] * t
    line_abs = np.floor(t / T).astype(np.int64)
    sw = np.where(line_abs % 2 == 0, 1.0, -1.0) if standard == "PAL" else np.ones(n)
    normal_line = ~(is_eq | is_broad)[2 * ln]            # the line starts with an ordinary sync pulse

    rr = row_of_line[ln]
    a0, al = sp["act0"] * us, sp["act"] * us
    act = (rr >= 0) & (tau >= a0) & (tau < a0 + al)
    x = (tau[act] - a0) / al * cols - 0.5
    x0 = np.clip(np.floor(x).astype(np.int64), 0, cols - 2)
    f = np.clip(x - x0, 0.0, 1.0)
    r = rr[act]

    def samp(a):
        return a[r, x0] * (1 - f) + a[r, x0 + 1] * f

    out[act] = setup + (100.0 - setup) * samp(y)        # optional black-level pedestal
    # finite rise time of sync and luminance edges
    k = np.arange(-4, 5)
    w = np.exp(-0.5 * (k / 1.3) ** 2)
    out = np.convolve(out, w / w.sum(), mode="same")

    if colour:
        b0 = sp["burst_start"] * us
        in_burst = normal_line & (tau >= b0) & (tau < b0 + sp["burst_cycles"] / sp["fsc"])
        if standard == "PAL":
            ph = np.where(sw > 0, 3 * np.pi / 4, -3 * np.pi / 4)
            out[in_burst] += sp["burst_amp"] * np.sin(wt[in_burst] + ph[in_burst])
        else:
            out[in_burst] += sp["burst_amp"] * np.sin(wt[in_burst] + np.pi)
        out[act] += (100.0 - setup) * (samp(u) * np.sin(wt[act]) + sw[act] * samp(v) * np.cos(wt[act]))
    return out


def fm_capture(video: np.ndarray, fs: float, sync_dev_hz: float = 1.57e6, sync_ire: float = 40.0,
               carrier_offset: float = 0.3e6, cnr_db: float = 40.0, invert: bool = False,
               audio: bool = True, seed: int = 1, amplitude: float = 500.0) -> Capture:
    """FM-modulate composite video (IRE) into a Capture with noise."""
    k = sync_dev_hz / sync_ire * (-1.0 if invert else 1.0)
    f = carrier_offset + k * (video - 30.0)                 # mid-grey near the carrier centre
    if audio:
        t = np.arange(len(video)) / fs
        f = f + 0.35e6 * np.sin(2 * np.pi * 6.5e6 * t)
    phase = 2 * np.pi * np.cumsum(f) / fs
    rng = np.random.default_rng(seed)
    sig = amplitude / 10 ** (cnr_db / 20) / np.sqrt(2)
    iq = amplitude * np.exp(1j * phase) + sig * (rng.standard_normal(len(video)) + 1j * rng.standard_normal(len(video)))
    return Capture(iq=iq.astype(np.complex64), fc=5800e6, fs=fs, bw=18e6, gain=40.0, t=1000.0)


def make_capture(standard: str, n: int = None, mode: str = "quality", t0: float = 0.0123, **kw) -> tuple:
    sp = SPECS[standard]
    if n is None:
        n = recommended_capture(standard, mode)["n"]
    img = pattern_image(sp["rows"], sp["cols"])
    comp_kw = {k: kw.pop(k) for k in ("colour", "interlaced", "setup") if k in kw}
    video = composite(img, standard, FS, n, t0=t0, **comp_kw)
    cap = fm_capture(video, FS, sync_ire=-sp["sync"], **kw)
    return cap, img


def bar_means(image: np.ndarray, rows: int, cols: int) -> np.ndarray:
    """Mean RGB (0..1) in the middle of each colour bar."""
    out = []
    for b in range(8):
        x0 = int((b + 0.3) * cols / 8)
        x1 = int((b + 0.7) * cols / 8)
        if b in (3, 4):                # the sawtooth strip overlaps the two centre bars
            x0, x1 = (int((b + 0.1) * cols / 8), int((b + 0.35) * cols / 8)) if b == 3 else \
                     (int((b + 0.65) * cols / 8), int((b + 0.9) * cols / 8))
        out.append(image[int(rows * 0.1): int(rows * 0.5), x0:x1].reshape(-1, 3).mean(axis=0) / 255.0)
    return np.array(out)


# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_colour_bars_decode(standard):
    sp = SPECS[standard]
    cap, img = make_capture(standard)
    dec = VideoDecoder()
    frames = dec.decode(cap)
    assert len(frames) == 1
    fr = frames[0]
    assert fr.standard == standard and dec.standard == standard
    assert fr.image.shape == (sp["rows"], sp["cols"], 3) and fr.image.dtype == np.uint8
    assert fr.locked and fr.colour
    assert fr.quality > 0.8
    got = bar_means(fr.image, sp["rows"], sp["cols"])
    err = np.abs(got - BAR_RGB)
    assert err.max() < 0.09, f"bar colours off by up to {err.max():.3f}:\n{np.round(got, 2)}"
    # whole picture, away from sharp transitions
    ref = img
    diff = np.abs(fr.image.astype(np.float64) / 255.0 - ref)
    assert np.median(diff) < 0.03
    assert diff.mean() < 0.06


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_rows_and_field_order(standard):
    sp = SPECS[standard]
    rows, cols = sp["rows"], sp["cols"]
    cap, img = make_capture(standard)
    fr = VideoDecoder().decode(cap)[0]
    strip = fr.image[:, int(cols * 0.48): int(cols * 0.52), 1].astype(np.float64).mean(axis=1) / 255.0
    want = img[:, int(cols * 0.5), 1]
    # Row r of the output is row r of the source: any slip of one row, or a
    # swap of the two fields, shows up as a sawtooth error of 1/32 per row.
    inner = np.ones(rows, bool)
    inner[np.arange(rows) % 32 < 2] = False       # skip the sawtooth resets
    inner[np.arange(rows) % 32 > 29] = False
    err = strip[inner] - want[inner]
    assert np.abs(err).max() < 0.02, f"row placement error {np.abs(err).max():.3f}"


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_inverted_polarity_and_offset(standard):
    sp = SPECS[standard]
    cap, img = make_capture(standard, invert=True, carrier_offset=-2.5e6)
    dec = VideoDecoder()
    fr = dec.decode(cap)[0]
    assert fr.locked and dec.polarity == -1
    assert fr.details["polarity"] == -1
    got = bar_means(fr.image, sp["rows"], sp["cols"])
    assert np.abs(got - BAR_RGB).max() < 0.09


def test_monochrome_source_has_no_colour():
    cap, img = make_capture("PAL", colour=False)
    fr = VideoDecoder().decode(cap)[0]
    assert fr.locked and not fr.colour
    assert np.all(fr.image[..., 0] == fr.image[..., 1])


def test_colour_can_be_disabled():
    cap, _ = make_capture("NTSC")
    fr = VideoDecoder(colour=False).decode(cap)[0]
    assert fr.locked and not fr.colour
    assert np.all(fr.image[..., 0] == fr.image[..., 2])


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_fast_mode_single_field(standard):
    sp = SPECS[standard]
    for t0 in (0.0, 0.0071, 0.0163, 0.0297):          # different field phases
        cap, img = make_capture(standard, mode="fast", t0=t0)
        frames = VideoDecoder().decode(cap)
        assert len(frames) == 1, f"t0={t0}"
        fr = frames[0]
        assert fr.locked and fr.details["coverage"] >= 0.97
        got = bar_means(fr.image, sp["rows"], sp["cols"])
        assert np.abs(got - BAR_RGB).max() < 0.1


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_any_capture_phase_gives_a_full_picture(standard):
    sp = SPECS[standard]
    frame_t = sp["lines"] / sp["fh"]
    for k in range(6):
        cap, img = make_capture(standard, t0=k * frame_t / 6 + 0.0004)
        frames = VideoDecoder().decode(cap)
        assert len(frames) == 1
        assert frames[0].locked and frames[0].details["rows_filled"] == 1.0, f"phase {k}"


def test_long_capture_gives_several_frames():
    n = int(0.11 * FS)
    cap, _ = make_capture("NTSC", n=n)
    frames = VideoDecoder().decode(cap)
    assert 2 <= len(frames) <= 3
    assert all(f.locked for f in frames)
    assert frames[0].t < frames[-1].t <= cap.t


def test_noisy_signal_still_locks_and_noise_does_not():
    cap, _ = make_capture("NTSC", cnr_db=12.0)
    fr = VideoDecoder().decode(cap)
    assert fr and fr[0].locked
    cap, _ = make_capture("NTSC", cnr_db=-10.0)
    for f in VideoDecoder().decode(cap):
        assert not f.locked


def test_non_video_returns_nothing():
    rng = np.random.default_rng(3)
    n = 400000
    noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64) * 30
    cw = (300 * np.exp(2j * np.pi * 0.013 * np.arange(n)) + noise).astype(np.complex64)
    # bursty wideband signal, Wi-Fi-like
    gate = (np.arange(n) // 20000) % 3 == 0
    ofdm = (noise * 10 * gate + noise).astype(np.complex64)
    dec = VideoDecoder()
    for iq in (noise, cw, ofdm):
        assert dec.decode(Capture(iq=iq, fc=5.8e9, fs=FS, bw=18e6, gain=40)) == []
    assert dec.decode(Capture(iq=noise[:100], fc=5.8e9, fs=FS, bw=18e6, gain=40)) == []


def test_state_and_reset():
    cap, _ = make_capture("PAL")
    dec = VideoDecoder()
    assert dec.standard is None
    dec.decode(cap)
    assert dec.standard == "PAL" and dec.polarity == 1
    dec.reset()
    assert dec.standard is None and dec.polarity is None
    forced = VideoDecoder(standard="NTSC")
    assert forced.decode(cap) == []            # a PAL signal is not decoded as NTSC


def test_recommended_capture():
    for std in (None, "NTSC", "PAL"):
        for mode in ("quality", "balanced", "fast"):
            p = recommended_capture(std, mode)
            assert {"fs", "bw", "n"} <= set(p)
            assert p["bw"] <= p["fs"]
            frame_ms = 40.0 if std != "NTSC" else 33.4
            need = frame_ms if mode != "fast" else frame_ms / 2
            assert 1e3 * p["n"] / p["fs"] > need + 1.0
    assert recommended_capture("ntsc")["n"] < recommended_capture(None)["n"]
    with pytest.raises(ValueError):
        recommended_capture("NTSC", "turbo")
    with pytest.raises(ValueError):
        recommended_capture("SECAM")


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_balanced_mode_rate(standard):
    """The 14 MSPS mode decodes a signal generated directly at that rate."""
    sp = SPECS[standard]
    p = recommended_capture(standard, "balanced")
    img = pattern_image(sp["rows"], sp["cols"])
    video = composite(img, standard, p["fs"], p["n"], t0=0.0031)
    cap = fm_capture(video, p["fs"], sync_ire=-sp["sync"])
    fr = VideoDecoder().decode(cap)
    assert len(fr) == 1 and fr[0].locked and fr[0].colour
    got = bar_means(fr[0].image, sp["rows"], sp["cols"])
    assert np.abs(got - BAR_RGB).max() < 0.1


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
def test_progressive_source(standard):
    sp = SPECS[standard]
    cap, img = make_capture(standard, interlaced=False)
    frames = VideoDecoder().decode(cap)
    assert frames, "no picture from a progressive source"
    fr = frames[-1]
    assert fr.locked and not fr.details["interlaced"]
    got = bar_means(fr.image, sp["rows"], sp["cols"])
    assert np.abs(got - BAR_RGB).max() < 0.1


def test_ntsc_black_level_pedestal_is_detected():
    """NTSC with 7.5 IRE setup and NTSC without both come out with true blacks."""
    sp = SPECS["NTSC"]
    for setup in (0.0, 7.5):
        cap, img = make_capture("NTSC", setup=setup)
        fr = VideoDecoder().decode(cap)[0]
        assert abs(fr.details["setup"] - setup / 100.0) < 0.01
        got = bar_means(fr.image, sp["rows"], sp["cols"])
        assert np.abs(got - BAR_RGB).max() < 0.09, f"setup {setup}"
    cap, _ = make_capture("NTSC", setup=7.5)
    lifted = VideoDecoder(setup=0.0).decode(cap)[0]
    black = lifted.image[int(480 * 0.1): int(480 * 0.5), int(7.3 * 80): int(7.7 * 80)].mean() / 255.0
    assert 0.05 < black < 0.1                 # forced off: the pedestal stays in the picture
