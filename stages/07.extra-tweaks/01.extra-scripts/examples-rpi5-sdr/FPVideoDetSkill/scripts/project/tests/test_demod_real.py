"""Decoder tests against the real FPV transmission.

`tests/data/demod_ntsc_real.npz` is one 36 ms burst (int8 I/Q, 20 MSPS) of the
analog NTSC feed recorded off the air on 5732 MHz. The tests that walk the full
set of recordings skip when `recordings/` is not present.
"""
from __future__ import annotations

import glob
import os

import numpy as np
import pytest

from fpvscan.demod import VideoDecoder, recommended_capture
from fpvscan.types import Capture

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "data", "demod_ntsc_real.npz")
REFERENCE = os.path.join(HERE, "data", "demod_ntsc_real_ref.png")
RECORDINGS = os.path.join(os.path.dirname(HERE), "recordings")


def load_fixture() -> Capture:
    if not os.path.exists(FIXTURE):
        pytest.skip("tests/data/demod_ntsc_real.npz not present (real captures are site-specific)")
    z = np.load(FIXTURE)
    iq = z["iq"].astype(np.float32).view(np.complex64).reshape(-1)
    return Capture(iq=iq, fc=float(z["fc"]), fs=float(z["fs"]), bw=float(z["bw"]), gain=0.0, t=100.0)


def thumb(image: np.ndarray) -> np.ndarray:
    """160x120 box-filtered copy, float."""
    h, w = image.shape[:2]
    return image.reshape(120, h // 120, 160, w // 160, 3).mean(axis=(1, 3))


def add_noise(cap: Capture, cnr_db: float, seed: int = 5) -> Capture:
    rng = np.random.default_rng(seed)
    amp = float(np.median(np.abs(cap.iq)))
    sig = amp / 10 ** (cnr_db / 20) / np.sqrt(2)
    nz = (rng.standard_normal(len(cap.iq)) + 1j * rng.standard_normal(len(cap.iq))) * sig
    return Capture(iq=(cap.iq + nz).astype(np.complex64), fc=cap.fc, fs=cap.fs, bw=cap.bw, gain=cap.gain, t=cap.t)


def test_real_ntsc_frame():
    from PIL import Image

    cap = load_fixture()
    dec = VideoDecoder()
    frames = dec.decode(cap)
    assert len(frames) == 1
    fr = frames[0]
    assert fr.standard == "NTSC" and fr.image.shape == (480, 640, 3)
    assert fr.locked and fr.colour and fr.quality > 0.9
    d = fr.details
    assert d["h_lock"] > 0.95 and d["v_lock"] and d["interlaced"]
    assert abs(d["line_rate_hz"] - 15734.3) < 2.0
    assert d["polarity"] == 1 and d["rows_filled"] == 1.0
    assert cap.t - 0.04 < fr.t <= cap.t
    # Matches the stored picture of the scene (an office seen from a desk, with OSD text).
    ref = np.asarray(Image.open(REFERENCE).convert("RGB"), dtype=np.float64)
    got = thumb(fr.image)
    assert np.mean(np.abs(got - ref)) < 5.0
    assert np.corrcoef(got.ravel(), ref.ravel())[0, 1] > 0.985
    # It is a colour picture: the yellow envelope in the middle of the scene.
    patch = fr.image[290:370, 350:400].reshape(-1, 3).mean(axis=0)
    assert patch[0] > patch[2] + 40 and patch[1] > patch[2] + 25


def test_real_frame_is_stable_between_decodes():
    """Two disjoint bursts cut from the same recording give the same picture."""
    cap = load_fixture()
    n = recommended_capture("NTSC", "fast")["n"]
    a = Capture(iq=cap.iq[:n], fc=cap.fc, fs=cap.fs, bw=cap.bw, gain=0.0)
    b = Capture(iq=cap.iq[-n:], fc=cap.fc, fs=cap.fs, bw=cap.bw, gain=0.0)
    dec = VideoDecoder()
    fa, fb = dec.decode(a), dec.decode(b)
    assert len(fa) == 1 and len(fb) == 1
    assert fa[0].locked and fb[0].locked
    assert fa[0].details["coverage"] >= 0.97
    ta, tb = thumb(fa[0].image), thumb(fb[0].image)
    assert np.corrcoef(ta.ravel(), tb.ravel())[0, 1] > 0.97


def test_real_interlace_order():
    """With the fields in the right order adjacent rows of a still scene agree
    better than with the fields swapped."""
    y = VideoDecoder(colour=False).decode(load_fixture())[0].image[..., 0].astype(np.float64)

    def roughness(img):
        return np.mean(np.abs(np.diff(img, axis=0)))

    swapped = y.copy()
    swapped[0::2], swapped[1::2] = y[1::2], y[0::2]
    assert roughness(y) < 0.9 * roughness(swapped)


def test_real_signal_with_added_noise():
    cap = load_fixture()
    fr = VideoDecoder().decode(add_noise(cap, 10.0))
    assert fr and fr[0].locked
    ref = thumb(VideoDecoder().decode(cap)[0].image).mean(axis=2)
    got = thumb(fr[0].image).mean(axis=2)
    assert np.corrcoef(got.ravel(), ref.ravel())[0, 1] > 0.95
    # Far below the FM threshold nothing may be reported as locked.
    for f in VideoDecoder().decode(add_noise(cap, -6.0)):
        assert not f.locked


def test_deinterlace_modes():
    cap = load_fixture()
    weave = VideoDecoder(deinterlace="weave").decode(cap)[0]
    blend = VideoDecoder(deinterlace="blend").decode(cap)[0]
    field = VideoDecoder(deinterlace="field").decode(cap)[0]
    assert weave.details["rows_filled"] == 1.0
    assert 0.45 < field.details["rows_filled"] < 0.55
    for f in (blend, field):
        assert f.locked or f.details["coverage"] >= 0.97
        assert np.corrcoef(thumb(f.image).ravel(), thumb(weave.image).ravel())[0, 1] > 0.98
    with pytest.raises(ValueError):
        VideoDecoder(deinterlace="nope")


def test_lower_sample_rate_still_decodes():
    """12 MSPS (anti-aliased) keeps lock and colour; used by the 'balanced' mode."""
    from scipy import signal

    cap = load_fixture()
    iq = signal.resample_poly(cap.iq, 3, 5, window=("kaiser", 8.0)).astype(np.complex64)
    fr = VideoDecoder().decode(Capture(iq=iq, fc=cap.fc, fs=cap.fs * 3 / 5, bw=10.8e6, gain=0.0))
    assert fr and fr[0].locked and fr[0].colour
    ref = thumb(VideoDecoder().decode(cap)[0].image)
    assert np.corrcoef(thumb(fr[0].image).ravel(), ref.ravel())[0, 1] > 0.98


# --------------------------------------------------------------------------- #
# The full recordings (not in git).
# --------------------------------------------------------------------------- #
def _rec(name):
    from fpvscan.radio import load_capture

    path = os.path.join(RECORDINGS, name)
    if not os.path.exists(path + ".npy"):
        pytest.skip(f"recording {name} not available")
    return load_capture(path)


def test_stream_buffers_decode_consistently():
    dec = VideoDecoder()
    thumbs = []
    for k in range(8):
        frames = dec.decode(_rec(f"stream_5732_20M_{k}"))
        assert len(frames) == 1 and frames[0].locked and frames[0].colour, f"buffer {k}"
        thumbs.append(thumb(frames[0].image))
    for a, b in zip(thumbs, thumbs[1:]):
        assert np.corrcoef(a.ravel(), b.ravel())[0, 1] > 0.95


@pytest.mark.parametrize("name", ["ntsc_5732_20M_auto", "test_5732_20M_g40", "test_5732_30M72_g40",
                                  "ntsc_wide_5745_61M44"])
def test_recordings_decode(name):
    frames = VideoDecoder().decode(_rec(name))
    assert frames and all(f.locked and f.standard == "NTSC" for f in frames)


@pytest.mark.parametrize("name", ["wifi_5200_20M", "wifi_5200_61M44", "ism_2437_20M", "ism_2462_20M",
                                  "ism_2440_61M44", "noise_5500_20M", "noise_5900_61M44",
                                  "noise_5770_30M72_g20"])
def test_non_video_recordings_give_nothing(name):
    assert VideoDecoder().decode(_rec(name)) == []


@pytest.mark.parametrize("name", ["ntsc_5732_20M_g10", "ntsc_5732_20M_g0"])
def test_buried_signal_is_not_reported_locked(name):
    for f in VideoDecoder().decode(_rec(name)):
        assert not f.locked


def test_all_recordings_never_crash():
    paths = sorted(glob.glob(os.path.join(RECORDINGS, "*.json")))
    if not paths:
        pytest.skip("no recordings")
    from fpvscan.radio import load_capture

    dec = VideoDecoder()
    for p in paths:
        try:
            cap = load_capture(p, max_samples=1 << 20)
        except Exception:
            continue                      # not a single-capture recording
        for f in dec.decode(cap):
            assert f.image.dtype == np.uint8 and f.image.ndim == 3
