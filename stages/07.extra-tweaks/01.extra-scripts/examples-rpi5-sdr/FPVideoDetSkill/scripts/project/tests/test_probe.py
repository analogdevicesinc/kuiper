"""probe_video: line sync in the FM-demodulated baseband, and nothing else."""
import numpy as np
import pytest

from fpvscan.probe import LINE_RATE, fm_discriminate, probe_video

try:
    from test_scan_fakes import burst_gate, capture_of, fm_video, load_fixture, noise, ofdm_like
except ImportError:  # tests collected as a package
    from tests.test_scan_fakes import burst_gate, capture_of, fm_video, load_fixture, noise, ofdm_like

N = 1 << 18
FS = 20e6


def test_fm_discriminate_measures_frequency():
    f0 = 1.25e6
    x = np.exp(2j * np.pi * f0 / FS * np.arange(4096)).astype(np.complex64)
    d = fm_discriminate(x, FS)
    assert len(d) == 4095
    assert np.allclose(d, f0, rtol=1e-3)


def test_real_ntsc_capture_is_video():
    cap = load_fixture("scan_ntsc_5732_20M")
    r = probe_video(cap)
    assert r.is_video and r.standard == "NTSC"
    assert abs(r.line_rate_hz - LINE_RATE["NTSC"]) / LINE_RATE["NTSC"] < 5e-4
    assert r.score > 0.6
    assert r.polarity == 1
    assert r.envelope_cv < 0.3
    assert abs(r.carrier_offset_hz) < 0.5e6       # the capture was centred on the carrier


@pytest.mark.parametrize("standard", ["NTSC", "PAL"])
@pytest.mark.parametrize("invert", [False, True])
def test_synthetic_video_standard_and_polarity(standard, invert):
    x = fm_video(N, FS, standard=standard, invert=invert) * 300 + noise(N, 15)
    r = probe_video(capture_of(x))
    assert r.is_video and r.standard == standard
    assert abs(r.line_rate_hz - LINE_RATE[standard]) / LINE_RATE[standard] < 5e-4
    assert r.polarity == (-1 if invert else 1)


def test_video_off_centre_reports_carrier_offset():
    k = np.arange(N)
    x = fm_video(N, FS) * np.exp(2j * np.pi * 2.0e6 / FS * k) * 300 + noise(N, 15)
    r = probe_video(capture_of(x))
    assert r.is_video
    assert abs(r.carrier_offset_hz - 2.0e6) < 0.3e6


def test_video_survives_low_carrier_to_noise():
    # 6 dB carrier-to-noise in the full 20 MHz: far below FM threshold for a
    # picture, but the sync periodicity is still unmistakable
    x = fm_video(N, FS) * 300 + noise(N, 300 / 10 ** (6 / 20))
    r = probe_video(capture_of(x))
    assert r.is_video and r.standard == "NTSC"


def test_noise_cw_and_ofdm_are_not_video():
    rng = np.random.default_rng(5)
    cases = {
        "noise": noise(N, 30, seed=1),
        "cw": 200 * np.exp(2j * np.pi * 0.013 * np.arange(N)) + noise(N, 10, seed=2),
        "ofdm": 200 * ofdm_like(N, FS, 16.6e6, rng) + noise(N, 10, seed=3),
        "bursty ofdm": 300 * ofdm_like(N, FS, 16.6e6, rng) * burst_gate(N, FS, 0.3, 1e-3, rng) + noise(N, 10, seed=4),
    }
    for name, x in cases.items():
        r = probe_video(capture_of(x))
        assert not r.is_video, name
        assert r.score < 0.2, (name, r.score)


def test_bursty_offset_carrier_is_not_video():
    # The trap that fooled a plain autocorrelation peak: a bursty carrier off
    # centre makes the demodulated baseband a slow rectangular wave whose
    # autocorrelation is high at every lag, including the line period.
    rng = np.random.default_rng(11)
    k = np.arange(N)
    gate = burst_gate(N, FS, 0.5, 0.6e-3, rng)
    x = 400 * gate * np.exp(2j * np.pi * 3e6 / FS * k) + noise(N, 20, seed=6)
    r = probe_video(capture_of(x))
    assert r.details["score_raw"] > 0.2          # the naive measure is fooled ...
    assert not r.is_video                        # ... the decision is not
    assert r.score < 0.2


def test_line_rate_periodicity_without_sync_pulse_is_not_video():
    # FM by a sine at exactly the NTSC line rate: periodic, but no sync pulse
    t = np.arange(N) / FS
    ph = 2 * np.pi * np.cumsum(2e6 * np.sin(2 * np.pi * LINE_RATE["NTSC"] * t)) / FS
    r = probe_video(capture_of(200 * np.exp(1j * ph) + noise(N, 10)))
    assert r.score > 0.8
    assert not r.is_video


def test_sync_like_pulses_at_wrong_rate_are_not_video():
    t = np.arange(N) / FS
    f = np.where((t * 15200.0) % 1.0 < 0.075, -3e6, 0.3e6)
    x = 200 * np.exp(1j * 2 * np.pi * np.cumsum(f) / FS) + noise(N, 10)
    assert not probe_video(capture_of(x)).is_video


def test_real_wifi_and_ism_traffic_are_not_video():
    for name in ("scan_ism_2440_61M44", "scan_wifi_5200_20M"):
        cap = load_fixture(name)
        r = probe_video(cap)
        assert not r.is_video, name
        assert r.score < 0.25, (name, r.score)
    # this is the window whose raw line-lag autocorrelation is 0.7
    assert probe_video(load_fixture("scan_ism_2440_61M44")).details["score_raw"] > 0.5


def test_short_and_empty_captures():
    assert not probe_video(capture_of(noise(2000))).is_video
    assert not probe_video(capture_of(np.zeros(N, dtype=np.complex64))).is_video
