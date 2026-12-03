"""End-to-end tests on the simulated radio: scan -> classify -> decode.

The simulator, the scanner and the decoder were written independently of each
other, so agreement here is a real cross-check rather than a round trip through
shared code.
"""
import json
import os

import numpy as np
import pytest

from fpvscan.cli import main as cli_main
from fpvscan.session import Session
from fpvscan.synth import SimRadio, default_scene, reference_picture, video_scene
from fpvscan.types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER


@pytest.fixture(scope="module")
def scanned():
    ses = Session(SimRadio(default_scene()))
    ses.scan()
    yield ses
    ses.close()


def _near(dets, f_mhz, tol_mhz=3.0):
    return [d for d in dets if abs(d.fc / 1e6 - f_mhz) <= tol_mhz]


def test_scan_finds_both_analog_feeds(scanned):
    analog = scanned.analog_feeds()
    found = sorted((d.channel, d.standard) for d in analog)
    assert found == [("A1", "PAL"), ("R3", "NTSC")]
    for d in analog:
        assert abs(d.fc - d.channel_fc) < 1e6           # carrier centre right to within 1 MHz
        assert d.duty_cycle > 0.9 and d.confidence > 0.8


def test_scan_does_not_call_other_signals_video(scanned):
    dets = scanned.detections
    truth = scanned.radio.truth()
    video_fcs = [t["fc"] for t in truth if t["kind"] == KIND_ANALOG]
    for d in dets:
        if d.kind == KIND_ANALOG:
            assert min(abs(d.fc - f) for f in video_fcs) < 2e6, f"false analog video at {d.fc / 1e6:.1f} MHz"
    link = _near(dets, 5800)
    assert link and link[0].kind == KIND_DIGITAL and "robable" in link[0].label
    for f in (5500, 2437):
        wifi = _near(dets, f, 8)
        assert wifi and all(d.kind == KIND_OTHER for d in wifi)
        assert min(d.duty_cycle for d in wifi) < 0.6     # reported as bursty


def test_strongest_analog_is_selected_and_decoded(scanned):
    best = scanned.strongest_analog()
    assert best.channel == "R3"
    scanned.select(best)
    frames = []
    for _ in range(6):
        frames += scanned.view_step()
        if len(frames) >= 2:
            break
    assert frames, "no picture decoded from the strongest feed"
    fr = frames[-1]
    assert fr.locked and fr.standard == "NTSC" and fr.image.shape == (480, 640, 3)
    assert fr.image.dtype == np.uint8 and fr.image.std() > 20   # an actual picture, not a flat field


@pytest.mark.parametrize("standard,shape", [("NTSC", (480, 640, 3)), ("PAL", (576, 768, 3))])
def test_decoded_picture_matches_what_was_transmitted(standard, shape):
    radio = SimRadio(video_scene(standard, "bars", fc=5800e6, power_dbm=-55.0))
    ses = Session(radio, ranges=[(5700e6, 5900e6)])
    ses.scan()
    feeds = ses.analog_feeds()
    assert len(feeds) == 1 and feeds[0].standard == standard and abs(feeds[0].fc - 5800e6) < 1e6
    ses.select(feeds[0])
    frames = []
    for _ in range(6):
        frames += ses.view_step()
        if frames:
            break
    ses.close()
    assert frames and frames[0].locked and frames[0].colour
    got = frames[0].image.astype(np.int16)
    ref = reference_picture("bars", standard).astype(np.int16)
    assert got.shape == shape == ref.shape
    err = np.abs(got - ref)
    assert np.median(err) <= 6                       # colours and levels right
    assert np.mean(err > 48) < 0.08                  # only bar edges may differ much


def test_headless_run_writes_everything(tmp_path):
    out = tmp_path / "run"
    rc = cli_main(["run", "--sim", "--out", str(out), "--frames", "2"])
    assert rc == 0
    data = json.load(open(out / "detections.json"))
    kinds = [d["kind"] for d in data["detections"]]
    assert kinds.count(KIND_ANALOG) == 2
    assert {f["channel"] for f in data["feeds"]} == {"R3", "A1"}
    assert all(f["frames_saved"] == 2 and f["locked_frames"] >= 2 for f in data["feeds"])
    assert (out / "spectrum.png").stat().st_size > 5000
    pngs = sorted(os.listdir(out / "frames"))
    assert len(pngs) == 4 and all(p.endswith(".png") for p in pngs)


class _OffRateRadio:
    """Reports its sample rate a hertz off, as the Pluto does at 20 MSPS."""

    def __init__(self, radio, delta_hz):
        self._radio, self._delta = radio, delta_hz
        self.limits = radio.limits

    def capture(self, *args, **kwargs):
        cap = self._radio.capture(*args, **kwargs)
        cap.fs = cap.fs + self._delta
        return cap

    def close(self):
        self._radio.close()


@pytest.mark.parametrize("delta_hz", [-1.0, 1.0])
def test_sweep_is_seamless_when_the_reported_rate_is_slightly_off(delta_hz):
    from fpvscan.report import split_segments
    ses = Session(_OffRateRadio(SimRadio(default_scene()), delta_hz), ranges=[(5325e6, 5975e6)])
    res = ses.scan()
    ses.close()
    f = np.asarray(res.spectrum.freqs)
    assert len(split_segments(f)) == 1                 # no bin dropped at a hop boundary
    assert np.all(np.diff(f) > 0)                      # and none duplicated
    assert sorted(d.channel for d in ses.analog_feeds()) == ["A1", "R3"]


def test_snr_does_not_depend_on_the_scan_range():
    wide = Session(SimRadio(default_scene()), ranges=[(5600e6, 5900e6)])
    wide.scan()
    narrow = Session(SimRadio(default_scene()), ranges=[(5731e6, 5733e6)])
    narrow.scan()
    a = [d for d in wide.analog_feeds() if d.channel == "R3"][0]
    b = [d for d in narrow.analog_feeds() if d.channel == "R3"][0]
    wide.close(); narrow.close()
    assert abs(a.snr_db - b.snr_db) < 4.0


def test_run_keeps_scan_results_when_viewing_fails(tmp_path, monkeypatch):
    import fpvscan.session as session_mod

    def broken_view_step(self):
        raise OSError("device unplugged")

    monkeypatch.setattr(session_mod.Session, "view_step", broken_view_step)
    out = tmp_path / "run"
    rc = cli_main(["run", "--sim", "--out", str(out), "--frames", "1"])
    assert rc == 1
    data = json.load(open(out / "detections.json"))
    assert sum(d["kind"] == KIND_ANALOG for d in data["detections"]) == 2
    assert all("unplugged" in f["error"] for f in data["feeds"])
    assert (out / "spectrum.png").exists()


def test_freq_without_video_is_not_reported_as_video(tmp_path):
    out = tmp_path / "run"
    rc = cli_main(["run", "--sim", "--freq", "5500", "--frames", "1", "--timeout", "2", "--out", str(out)])
    assert rc == 2
    data = json.load(open(out / "detections.json"))
    assert [d["kind"] for d in data["detections"]] == [KIND_OTHER]


def test_bad_arguments_fail_before_the_radio_is_opened(capsys):
    assert cli_main(["scan", "--sim", "--range", "5600-5950"]) == 1
    assert "LO:HI" in capsys.readouterr().err
    assert cli_main(["scan", "--uri", "ip:"]) == 1
    assert "explicitly" in capsys.readouterr().err


def _fade(cap, depth, fraction, field_rate=59.94, noise_rms=4.0):
    """Drop the amplitude to `depth` for `fraction` of every field, as a deep
    frequency-selective fade does when the picture sweeps through the notch."""
    from fpvscan.types import Capture
    t = np.arange(len(cap.iq)) / cap.fs
    gate = np.where((t % (1.0 / field_rate)) < fraction / field_rate, depth, 1.0).astype(np.float32)
    rng = np.random.default_rng(1)
    nz = (rng.standard_normal(len(t)) + 1j * rng.standard_normal(len(t))) * noise_rms
    return Capture(iq=(cap.iq * gate + nz).astype(np.complex64), fc=cap.fc, fs=cap.fs, bw=cap.bw, gain=cap.gain)


def test_feed_in_a_deep_fade_is_still_classified_as_video():
    from fpvscan.classify import CONTINUOUS_DUTY, measure
    from fpvscan.synth import make_video_capture
    cap = make_video_capture("NTSC", "bars", fs=20e6, n=1 << 20, snr_db=35, amplitude=400)
    m = measure(_fade(cap, depth=0.04, fraction=0.25), bw_hint=15e6)
    assert m.duty < CONTINUOUS_DUTY            # it does look intermittent...
    assert m.analog and m.standard == "NTSC"   # ...but line sync in every probe says video


def test_high_duty_bursts_are_never_video():
    from fpvscan.classify import measure
    from fpvscan.synth import WifiEmitter, make_emitter_capture
    for duty in (0.6, 0.75, 0.88):
        cap = make_emitter_capture(WifiEmitter(fc=5800e6, power_dbm=-50.0, duty_cycle=duty),
                                   fs=20e6, duration=0.05, snr_db=30)
        assert not getattr(measure(cap, bw_hint=17e6), "analog", False), duty


def _measurement_with_probes(score, sync_seen, duty=1.0, rate_error=4e-5, lines=64, rates=(15734.9, 15734.6, 15735.1)):
    """A Measurement as the classifier builds it, with hand-made sync probes."""
    from fpvscan.classify import Measurement
    from fpvscan.types import VideoProbe

    def probe(rate):
        return VideoProbe(is_video=bool(sync_seen and score >= 0.35), standard="NTSC" if sync_seen else None,
                          line_rate_hz=rate, score=score,
                          details={"nearest_standard": "NTSC", "rate_ok": True, "sync_seen": sync_seen,
                                   "line_rate_error": rate_error, "lines_used": lines})

    m = Measurement(present=True, fc=5732e6, bw=10e6, duty=duty, gain=40.0, fs=20e6)
    m.probe, m.probe_a, m.probe_b = (probe(r) for r in rates)
    return m


def test_strong_exact_periodicity_counts_as_video_when_the_sync_pulse_is_smeared():
    """Heavy multipath puts FM clicks on the sync tips: the pulse-shape test
    fails, yet the baseband repeats at exactly the line rate in every probe."""
    from fpvscan.classify import _decide_analog
    m = _measurement_with_probes(score=0.67, sync_seen=False)
    _decide_analog(m, shift_hz=0.0, cap_fc=5732e6)
    assert m.analog and m.sync_distorted and not m.weak and m.standard == "NTSC"


@pytest.mark.parametrize("kwargs", [
    dict(score=0.30, sync_seen=False),                      # periodicity not strong enough
    dict(score=0.67, sync_seen=False, duty=0.8),            # not continuous
    dict(score=0.67, sync_seen=False, rate_error=2e-3),     # line rate not exact
    dict(score=0.67, sync_seen=False, lines=4),             # too few lines to trust the rate
    dict(score=0.67, sync_seen=False, rates=(15734.9, 15700.0, 15760.0)),   # halves disagree
])
def test_smeared_sync_needs_every_other_piece_of_evidence(kwargs):
    from fpvscan.classify import _decide_analog
    m = _measurement_with_probes(**kwargs)
    _decide_analog(m, shift_hz=0.0, cap_fc=5732e6)
    assert not m.analog
