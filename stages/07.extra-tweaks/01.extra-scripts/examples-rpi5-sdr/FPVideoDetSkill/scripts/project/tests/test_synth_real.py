"""The simulator's model against recordings of the transmitter and receiver it
was tuned on (analog NTSC on 5732 MHz with a 6.5 MHz audio subcarrier).

These comparisons are specific to that site, so the module is skipped unless
its recordings (`ntsc_5732_20M_auto` and the others named below) are present.
`tests/test_site_recordings.py` is the portable counterpart.
"""
import os

import numpy as np
import pytest
from scipy import signal

from fpvscan.probe import probe_video
from fpvscan.radio import load_capture
from fpvscan.synth import SimRadio, WifiEmitter, measure_video, video_scene

REC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings")
pytestmark = pytest.mark.skipif(
    not os.path.exists(os.path.join(REC, "ntsc_5732_20M_auto.json")),
    reason="needs the original site's recordings (ntsc_5732_20M_auto and others); site-specific")


def rec(name, n=None):
    return load_capture(os.path.join(REC, name), max_samples=n)


def rms(x):
    return float(np.sqrt(np.mean(np.abs(x) ** 2)))


def edge_over_centre_db(cap):
    f, p = signal.welch(cap.iq, fs=cap.fs, nperseg=1024, return_onesided=False, detrend=False)
    return 10 * np.log10(p[np.abs(f) > 0.47 * cap.fs].mean() / p[np.abs(f) < 0.1 * cap.fs].mean())


@pytest.fixture(scope="module")
def real():
    return rec("ntsc_5732_20M_auto", 1 << 21)


@pytest.fixture(scope="module")
def sim():
    return SimRadio(video_scene("NTSC", "bars"), seed=3).capture(5732e6, 20e6, 18e6, 1 << 21)


def test_ntsc_timing_matches_the_transmitter(real, sim):
    a, b = measure_video(real), measure_video(sim)
    assert a["valid"] and b["valid"]
    assert b["line_rate"] == pytest.approx(a["line_rate"], rel=5e-5)
    assert b["hsync_width"] == pytest.approx(a["hsync_width"], abs=0.15e-6)
    assert b["field_period"] == pytest.approx(a["field_period"], rel=1e-4)
    assert set(a["broad_per_field"]) == set(b["broad_per_field"]) == {6}
    assert a["n_eq"] == 2 * a["n_broad"] and b["n_eq"] == 2 * b["n_broad"]
    for m in (a, b):                                   # both interlaced: vertical sync alternates by half a line
        ph = np.array(m["vsync_line_phase"])
        assert np.all(np.abs(((ph[1:] - ph[:-1]) % 1.0) - 0.5) < 0.02)


def test_ntsc_levels_and_subcarriers_match_the_transmitter(real, sim):
    a, b = measure_video(real), measure_video(sim)
    assert b["sync_depth"] == pytest.approx(a["sync_depth"], rel=0.12)        # FM deviation
    assert b["burst_start"] == pytest.approx(a["burst_start"], abs=0.4e-6)
    assert b["burst_duration"] == pytest.approx(a["burst_duration"], abs=0.3e-6)
    assert b["burst_freq"] == pytest.approx(a["burst_freq"], abs=6e3)
    # the real transmitter's chroma is about 2 dB hotter than the standard says
    assert 0.6 < b["burst_amplitude"] / a["burst_amplitude"] < 1.1
    assert b["subcarrier_6.5"] == pytest.approx(a["subcarrier_6.5"], rel=0.25)  # audio subcarrier
    assert a["subcarrier_6.0"] < 0.2 * a["subcarrier_6.5"] and b["subcarrier_6.0"] < 0.2 * b["subcarrier_6.5"]
    assert abs(a["carrier_offset"]) < 150e3 and abs(b["carrier_offset"]) < 150e3   # AC-coupled modulator
    assert 0.04 < a["envelope_cv"] < 0.2 and 0.04 < b["envelope_cv"] < 0.2          # echo ripple on FM


def test_signal_level_and_gain_match_the_transmitter(real, sim):
    assert sim.gain == pytest.approx(real.gain, abs=3)                   # auto-ranging lands in the same place
    assert np.abs(sim.iq).mean() == pytest.approx(np.abs(real.iq).mean(), rel=0.3)


def test_probe_sees_both_the_same_way(real, sim):
    pa, pb = probe_video(real), probe_video(sim)
    assert pa.is_video and pb.is_video
    assert pa.standard == pb.standard == "NTSC"
    assert pa.polarity == pb.polarity == 1
    assert pb.line_rate_hz == pytest.approx(pa.line_rate_hz, rel=2e-4)
    # off-centre, as a scanner first sees it
    off_real = probe_video(rec("ntsc_offs_5737_20M"))
    off_sim = probe_video(SimRadio(video_scene("NTSC", "bars"), seed=3).capture(5737e6, 20e6, 18e6, 1 << 20))
    assert off_real.is_video == off_sim.is_video


def test_noise_floor_matches_recordings():
    r = SimRadio(scene=[], seed=1)
    for name, fc, fs, bw, tol in (("noise_5500_20M", 5500e6, 20e6, 18e6, 0.08),
                                  ("noise_5770_30M72_g20", 5770e6, 30.72e6, 28e6, 0.1)):
        real_n = rec(name)
        sim_n = r.capture(fc, fs, bw, len(real_n.iq), gain=real_n.gain)
        assert rms(sim_n.iq) == pytest.approx(rms(real_n.iq), rel=tol), name
        assert edge_over_centre_db(sim_n) == pytest.approx(edge_over_centre_db(real_n), abs=1.5), name
    # at 61.44 MSPS (recorded at 5900 MHz) the model is 1.5 dB high: accepted, see simradio.py
    wide_real = rec("noise_5900_61M44")
    wide_sim = r.capture(5900e6, 61.44e6, 56e6, len(wide_real.iq), gain=wide_real.gain)
    assert 0.9 < rms(wide_sim.iq) / rms(wide_real.iq) < 1.3
    assert edge_over_centre_db(wide_sim) == pytest.approx(edge_over_centre_db(wide_real), abs=2.0)


def test_wifi_emitter_resembles_real_traffic():
    real_w = rec("wifi_5200_20M")

    def burst_stats(iq, fs):
        p = np.abs(iq) ** 2
        w = int(fs * 10e-6)
        ps = signal.fftconvolve(p, np.ones(w) / w, mode="same")
        on = ps > 6 * np.percentile(ps, 20)
        n_bursts = int(np.sum(np.diff(on.astype(np.int8)) == 1))
        return float(on.mean()), n_bursts

    duty_r, n_r = burst_stats(real_w.iq, real_w.fs)
    sim_radio = SimRadio([WifiEmitter(fc=5200e6, power_dbm=-45.0, duty_cycle=0.08, burst_ms=(0.04, 0.5))], seed=2)
    sim_w = sim_radio.capture(5200e6, 20e6, 18e6, len(real_w.iq), gain=real_w.gain)
    duty_s, n_s = burst_stats(sim_w.iq, sim_w.fs)
    assert 0.01 < duty_r < 0.5 and 0.01 < duty_s < 0.5                    # both bursty
    assert n_r > 10 and n_s > 10
    assert real_w.clipped and sim_w.clipped                               # both overload at maximum gain
    assert not probe_video(real_w).is_video and not probe_video(sim_w).is_video
    env_r, env_s = np.abs(real_w.iq), np.abs(sim_w.iq)
    assert env_r.std() / env_r.mean() > 1.5 and env_s.std() / env_s.mean() > 1.5
