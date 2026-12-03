"""Checks against this site's own recordings of the feed.

`scripts/bringup/06_record_dataset.py` (in the FPVideoDetection skill) records a
small dataset under `recordings/` with fixed names: the feed, eight consecutive
viewer bursts, the feed off-centre, and an empty frequency. These tests decode
it, whatever the frequency and standard happen to be. Each one skips when its
recording is absent, so the suite still runs on a machine that has none.
"""
import glob
import os

import numpy as np
import pytest

from fpvscan.demod import VideoDecoder
from fpvscan.probe import probe_video
from fpvscan.radio import load_capture

REC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings")


def rec(name, max_samples=None):
    path = os.path.join(REC, name)
    if not os.path.exists(path + ".npy"):
        pytest.skip(f"recordings/{name} not present (record it with 06_record_dataset.py)")
    return load_capture(path, max_samples=max_samples)


def thumb(image):
    h, w = image.shape[:2]
    return image[: h // 8 * 8, : w // 8 * 8].reshape(h // 8, 8, w // 8, 8, 3).mean(axis=(1, 3))


def test_feed_is_recognised_and_decoded():
    cap = rec("video_20M_auto")
    p = probe_video(cap)
    assert p.is_video and p.standard in ("NTSC", "PAL")
    frames = VideoDecoder().decode(cap)
    assert len(frames) >= 3                                   # 210 ms holds several pictures
    assert all(f.standard == p.standard for f in frames)
    assert sum(f.locked for f in frames) >= len(frames) - 1
    assert frames[0].image.shape == ((480, 640, 3) if p.standard == "NTSC" else (576, 768, 3))
    assert frames[0].image.std() > 15                         # a picture, not a flat field


def test_viewer_bursts_each_give_one_locked_picture():
    dec = VideoDecoder()
    thumbs = []
    for k in range(8):
        frames = dec.decode(rec(f"stream_20M_{k}"))
        assert len(frames) == 1 and frames[0].locked, f"burst {k}"
        thumbs.append(thumb(frames[0].image).mean(axis=2))
    # Consecutive pictures of a scene 100 ms apart look alike (allowing for motion).
    corr = [np.corrcoef(a.ravel(), b.ravel())[0, 1] for a, b in zip(thumbs, thumbs[1:])]
    assert np.median(corr) > 0.8


@pytest.mark.parametrize("name", ["video_offs_20M", "video_wide_61M44"])
def test_feed_off_centre_still_decodes(name):
    cap = rec(name)
    assert probe_video(cap).is_video or name == "video_wide_61M44"   # the wide capture is probed band-limited by the scanner
    frames = VideoDecoder().decode(cap)
    assert frames and any(f.locked for f in frames)


@pytest.mark.parametrize("name", ["noise_20M", "noise_61M44"])
def test_empty_frequency_gives_nothing(name):
    cap = rec(name)
    assert not probe_video(cap).is_video
    assert VideoDecoder().decode(cap) == []


def test_other_signals_are_not_video():
    paths = sorted(glob.glob(os.path.join(REC, "other_*.json")))
    if not paths:
        pytest.skip("no recordings/other_* (record some with 06_record_dataset.py --other <MHz>)")
    for p in paths:
        cap = load_capture(p)
        assert not probe_video(cap).is_video, os.path.basename(p)
        assert not any(f.locked for f in VideoDecoder().decode(cap)), os.path.basename(p)
