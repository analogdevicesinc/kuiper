"""Tests for the shared pieces: channel table, recordings, replay, reports."""
import json

import numpy as np
import pytest

from fpvscan.channels import CHANNELS, SCAN_RANGES, nearest_channel
from fpvscan.radio import ReplaySource, iq_from_int16, load_capture, save_capture
from fpvscan.report import detections_json, detections_table, render_spectrum_png, split_segments
from fpvscan.session import parse_ranges
from fpvscan.types import KIND_ANALOG, KIND_OTHER, Capture, Detection, RadioSource, Spectrum


def test_channel_table():
    assert CHANNELS["R3"] == 5732e6
    assert CHANNELS["A1"] == 5865e6 and CHANNELS["E8"] == 5945e6 and CHANNELS["L1"] == 5362e6
    lo, hi = SCAN_RANGES["5.8G"]
    assert all(lo < f < hi for name, f in CHANNELS.items() if name[0] in "ABEFRL" and len(name) == 2)


def test_nearest_channel():
    assert nearest_channel(5732.4e6) == ("R3", 5732e6)
    assert nearest_channel(5769.2e6)[0] == "R4"
    assert nearest_channel(5880e6)[0] == "R7"          # R7 and F8 coincide: Raceband preferred
    assert nearest_channel(5200e6) == (None, None)     # Wi-Fi channel 40 is not an FPV channel


def test_iq_conversion():
    raw = np.array([[1, -2], [3, 4]], dtype=np.int16)
    iq = iq_from_int16(raw)
    assert iq.dtype == np.complex64
    assert np.allclose(iq, [1 - 2j, 3 + 4j])


def _cap(fc=5732e6, fs=20e6, n=4096, seed=0):
    rng = np.random.default_rng(seed)
    iq = (rng.integers(-500, 500, n) + 1j * rng.integers(-500, 500, n)).astype(np.complex64)
    return Capture(iq=iq, fc=fc, fs=fs, bw=18e6, gain=40.0, t=123.0)


def test_save_load_roundtrip(tmp_path):
    cap = _cap()
    save_capture(cap, str(tmp_path / "a"))
    back = load_capture(str(tmp_path / "a"))
    assert np.array_equal(back.iq, cap.iq)
    assert (back.fc, back.fs, back.bw, back.gain) == (cap.fc, cap.fs, cap.bw, cap.gain)
    assert load_capture(str(tmp_path / "a.npy")).fc == cap.fc
    meta = json.load(open(tmp_path / "a.json"))
    assert meta["n"] == len(cap.iq)


def test_replay_source(tmp_path):
    cap = _cap(n=8192)
    save_capture(cap, str(tmp_path / "v"))
    src = ReplaySource(str(tmp_path))
    assert isinstance(src, RadioSource)
    a = src.capture(5732e6, 20e6, 18e6, 4096)
    b = src.capture(5732e6, 20e6, 18e6, 4096)
    c = src.capture(5732e6, 20e6, 18e6, 4096)        # wraps to the start
    assert np.array_equal(a.iq, cap.iq[:4096]) and np.array_equal(b.iq, cap.iq[4096:])
    assert np.array_equal(c.iq, a.iq)
    far = src.capture(5200e6, 20e6, 18e6, 4096)      # nothing recorded there: noise
    assert len(far.iq) == 4096 and np.abs(far.iq).mean() < 50
    # A request off the recording's centre is frequency-shifted to match.
    tone = Capture(iq=(400 * np.exp(2j * np.pi * 0.1 * np.arange(8192))).astype(np.complex64),
                   fc=5800e6, fs=20e6, bw=18e6, gain=30.0)
    save_capture(tone, str(tmp_path / "tone"))
    src2 = ReplaySource(str(tmp_path / "tone"))
    got = src2.capture(5801e6, 20e6, 18e6, 4096)      # tone at +2 MHz abs offset -> +1 MHz relative
    spec = np.abs(np.fft.fft(got.iq))
    assert abs(np.fft.fftfreq(4096, 1 / 20e6)[spec.argmax()] - 1e6) < 20e3


def test_parse_ranges():
    assert parse_ranges() == list(SCAN_RANGES.values())
    assert parse_ranges(["5.8G"]) == [SCAN_RANGES["5.8G"]]
    assert parse_ranges(None, ["5600:5950"]) == [(5600e6, 5950e6)]
    with pytest.raises(ValueError):
        parse_ranges(["9G"])
    with pytest.raises(ValueError):
        parse_ranges(None, ["5900:5600"])


def _dets():
    return [Detection(fc=5732e6, bw=14e6, power_db=-40, snr_db=45, kind=KIND_ANALOG, label="Analog FM video (NTSC)",
                      standard="NTSC", channel="R3", channel_fc=5732e6, confidence=0.9,
                      details={"probe": np.float32(0.9), "arr": np.arange(3)}),
            Detection(fc=5800e6, bw=20e6, power_db=-70, snr_db=20, kind=KIND_OTHER, label="Wi-Fi", duty_cycle=0.2)]


def test_reports(tmp_path):
    dets = _dets()
    table = detections_table(dets)
    assert "R3" in table and "5732.0" in table and "Analog FM video (NTSC)" in table
    assert detections_table([]) == "No signals detected."
    obj = detections_json(dets, source="test")
    text = json.dumps(obj)                                # must be serialisable, numpy values included
    assert json.loads(text)["detections"][0]["channel"] == "R3"

    f = np.concatenate([np.arange(2360e6, 2520e6, 50e3), np.arange(5325e6, 5975e6, 50e3)])
    assert len(split_segments(f)) == 2
    psd = -90 + 40 * np.exp(-((f - 5732e6) / 6e6) ** 2)
    img = render_spectrum_png(Spectrum(freqs=f, psd_db=psd, psd_max_db=psd + 5), dets, str(tmp_path / "s.png"))
    assert img.size == (1500, 560) and (tmp_path / "s.png").stat().st_size > 5000
    # Something was drawn in the analog-video colour.
    px = np.asarray(img).reshape(-1, 3).astype(int)
    assert (np.abs(px - np.array([0xF4, 0x72, 0x30])).sum(axis=1) < 30).any()


def test_nearest_channel_prefers_the_nearer_one():
    assert nearest_channel(5865.6e6)[0] == "B8"        # B8 is 0.4 MHz away, A1 0.6 MHz
    assert nearest_channel(5865.2e6)[0] == "A1"
    assert nearest_channel(5732.7e6)[0] == "B1"
    assert nearest_channel(5732.2e6)[0] == "R3"


def test_replay_recentring_does_not_fold_signals_back(tmp_path):
    fs, n = 20e6, 1 << 15
    k = np.arange(n)
    rng = np.random.default_rng(3)
    noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 3
    tone = Capture(iq=(400 * np.exp(2j * np.pi * (-8e6 / fs) * k) + noise).astype(np.complex64),
                   fc=5800e6, fs=fs, bw=18e6, gain=30.0)             # a signal at 5792 MHz
    save_capture(tone, str(tmp_path / "t"))
    got = ReplaySource(str(tmp_path / "t")).capture(5806e6, fs, 18e6, n)   # 5792 is now outside the band
    spec = np.abs(np.fft.fft(got.iq)) / n
    assert spec.max() < 5                              # nothing wrapped round to 5812 MHz
    assert len(got.iq) == n


def test_replay_returns_full_length_from_a_short_recording(tmp_path):
    save_capture(_cap(n=3000), str(tmp_path / "short"))
    got = ReplaySource(str(tmp_path / "short")).capture(5732e6, 20e6, 18e6, 8192)
    assert len(got.iq) == 8192
