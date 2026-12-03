"""Sweep planning, stitching and the end-to-end scan on a synthetic scene."""
import json
import os

import numpy as np
import pytest

from fpvscan.channels import SCAN_RANGES
from fpvscan.detect import find_candidates
from fpvscan.radio import ReplaySource
from fpvscan.scan import (DEFAULT_RANGES, RecordingRadio, Scanner, ScanResult, SweepSpectrum, gain_request,
                          max_gain, scan)
from fpvscan.types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER, Spectrum

try:
    from test_scan_fakes import NOISE_DBFS_HZ, Emitter, FakeRadio
except ImportError:
    from tests.test_scan_fakes import NOISE_DBFS_HZ, Emitter, FakeRadio

BAND = [(5650e6, 5830e6)]          # a small range keeps the tests quick
RECORDED_SCAN = os.path.join(os.path.dirname(__file__), "..", "recordings", "sweep_live1")


def test_default_ranges_are_the_three_bands_5g8_first():
    assert DEFAULT_RANGES[0] == SCAN_RANGES["5.8G"]
    assert set(DEFAULT_RANGES) == set(SCAN_RANGES.values())


def test_plan_covers_every_range_without_gaps_or_slivers():
    sc = Scanner(FakeRadio([]))
    plan = sc.plan()
    assert len(plan) == 28
    for ri, (lo, hi) in enumerate(sc.ranges):
        hops = [h for h in plan if h[3] == ri]
        assert abs(hops[0][1] - lo) < 1.0 and abs(hops[-1][2] - hi) < 1.0
        for a, b in zip(hops[:-1], hops[1:]):
            assert abs(a[2] - b[1]) < 1.0                      # contiguous
        for fc, f0, f1, _ in hops:
            assert f1 - f0 <= 44.1e6                           # inside the flat part of the passband
            assert f1 - f0 > 20e6                              # no sliver hop at the end
            assert abs(0.5 * (f0 + f1) - fc) < 12e6
            assert sc.radio.limits.fc_min <= fc <= sc.radio.limits.fc_max


def test_gain_request_is_band_limited_and_always_rewritten():
    assert max_gain(5.8e9) == 62 and max_gain(2.4e9) == 71 and max_gain(1.2e9) == 73
    assert gain_request(73, 5.8e9) == 62.25
    assert gain_request(73, 1.2e9) == 73.25
    assert gain_request(-5, 5.8e9) == 0.25
    assert gain_request(57.6, 2.4e9) == 58.25


def test_sweep_of_noise_is_flat_at_the_receiver_floor():
    sc = Scanner(FakeRadio([]), ranges=BAND)
    spec = sc.sweep()
    assert isinstance(spec, SweepSpectrum) and isinstance(spec, Spectrum)
    assert spec.complete
    f = spec.freqs
    assert np.all(np.diff(f) > 0)
    assert np.allclose(np.diff(f), sc.rbw, rtol=1e-6)          # one uniform grid across hops
    assert abs(f[0] - BAND[0][0]) < sc.rbw and abs(f[-1] - BAND[0][1]) < 2 * sc.rbw
    for arr in (spec.psd_db, spec.psd_min_db, spec.psd_max_db, spec.floor_db, spec.gain_db):
        assert len(arr) == len(f)
    expected = NOISE_DBFS_HZ + 10 * np.log10(sc.rbw * 1.5)     # density x noise bandwidth of a Hann bin
    assert abs(spec.noise_floor_db - expected) < 1.5
    assert abs(np.median(spec.psd_db) - expected) < 1.0
    # no LO-leakage spike left at the hop centres, no steps at the hop joins
    assert spec.psd_db.max() - np.median(spec.psd_db) < 3.5
    assert len(spec.hops) == len(sc.plan())


def test_sweep_progress_is_called_per_hop_with_growing_spectrum():
    sc = Scanner(FakeRadio([]), ranges=BAND)
    calls = []
    sc.sweep(lambda stage, frac, spec: calls.append((stage, frac, len(spec.freqs), spec.complete)))
    assert len(calls) == len(sc.plan())
    assert all(c[0] == "sweep" for c in calls)
    fracs = [c[1] for c in calls]
    assert fracs == sorted(fracs) and fracs[-1] == 1.0
    sizes = [c[2] for c in calls]
    assert sizes == sorted(sizes) and sizes[0] > 0
    assert not any(c[3] for c in calls)


def test_power_is_referred_to_gain_and_clipping_hops_are_repeated():
    quiet = FakeRadio([Emitter(5700e6, "cw", power_db=-80.0)])
    spec = Scanner(quiet, ranges=BAND).sweep()
    k = int(np.argmax(spec.psd_db))
    assert abs(spec.freqs[k] - 5700e6) < 100e3
    assert abs(spec.psd_db[k] - (-80.0)) < 2.0
    assert all(h.attempts == 1 for h in spec.hops)

    loud = FakeRadio([Emitter(5700e6, "cw", power_db=-40.0)])   # clips at the sweep gain
    spec = Scanner(loud, ranges=BAND).sweep()
    k = int(np.argmax(spec.psd_db))
    assert abs(spec.psd_db[k] - (-40.0)) < 2.0                  # same reference although the gain differs
    hop = [h for h in spec.hops if h.f_lo <= 5700e6 < h.f_hi][0]
    assert hop.attempts > 1 and hop.clipped_fraction <= 1e-3
    assert hop.gain < max(h.gain for h in spec.hops)
    assert hop.floor_db > min(h.floor_db for h in spec.hops) - 0.5


def test_sweep_duty_cycle_is_time_resolved():
    scene = [Emitter(5700e6, "ntsc", power_db=-70.0),                                  # FM: continuous
             Emitter(5790e6, "ofdm", power_db=-70.0, bw=16.6e6, duty=0.4, burst_s=0.2e-3)]
    spec = Scanner(FakeRadio(scene), ranges=BAND).sweep()
    assert spec.band_duty(5697e6, 5703e6) > 0.95
    assert 0.15 < spec.band_duty(5782e6, 5798e6) < 0.7
    assert spec.band_duty(5740e6, 5746e6) == 0.0                                       # nothing there
    assert spec.band_duty(1000e6, 1010e6) is None                                      # not swept
    cands = {round(c.fc / 1e6 / 5) * 5: c for c in find_candidates(spec)}
    assert cands[5700].continuous and cands[5700].duty_hint > 0.95
    assert not cands[5790].continuous and cands[5790].duty_hint < 0.7


def test_scan_finds_ntsc_video_on_raceband_3():
    res = scan(FakeRadio([Emitter(5732e6, "ntsc", power_db=-55.0)]), ranges=BAND)
    assert isinstance(res, ScanResult)
    assert len(res.detections) == 1                              # aliases and images are not reported
    d = res.detections[0]
    assert d.kind == KIND_ANALOG and d.standard == "NTSC"
    assert "NTSC" in d.label and "Analog" in d.label
    assert d.channel == "R3" and d.channel_fc == 5732e6
    assert abs(d.fc - 5732e6) < 1e6
    assert 3e6 < d.bw < 9e6
    assert d.duty_cycle > 0.95 and d.snr_db > 30 and d.confidence > 0.9
    json.dumps(res.to_json())                                    # serialisable as is


def test_scan_rejects_ghosts_of_a_strong_signal():
    # Strong enough that its IQ image and its out-of-band aliases show up in
    # the sweep as candidates. None of them is there on retune.
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-38.0)])
    res = scan(radio, ranges=[(5600e6, 5900e6)])
    assert len(res.candidates) > 1                                # the sweep did see ghosts
    assert len(res.detections) == 1 and res.detections[0].kind == KIND_ANALOG
    assert abs(res.detections[0].fc - 5732e6) < 1e6
    reasons = [r["reason"] for r in res.rejected]
    assert any("retune" in r or "neighbouring" in r or "weak" in r for r in reasons)


def test_scan_identifies_pal_with_inverted_polarity():
    res = scan(FakeRadio([Emitter(5800e6, "pal", power_db=-75.0, invert=True)]), ranges=BAND)
    analog = [d for d in res.detections if d.kind == KIND_ANALOG]
    assert len(analog) == 1
    assert analog[0].standard == "PAL" and analog[0].channel == "F4"
    assert analog[0].details["polarity"] == -1


def test_scan_classes_and_order():
    scene = [
        Emitter(5745e6, "ofdm", power_db=-70.0, bw=16.6e6, duty=0.4, burst_s=0.3e-3),   # Wi-Fi
        Emitter(5700e6, "ofdm", power_db=-78.0, bw=18.0e6),                             # continuous OFDM
        Emitter(5800e6, "ntsc", power_db=-85.0),
    ]
    res = scan(FakeRadio(scene), ranges=BAND)
    kinds = [d.kind for d in res.detections]
    assert kinds == [KIND_ANALOG, KIND_DIGITAL, KIND_OTHER]
    video, digital, wifi = res.detections
    assert abs(video.fc - 5800e6) < 1e6 and video.channel == "F4"
    assert abs(digital.fc - 5700e6) < 1.5e6 and "Probable digital video" in digital.label
    assert 14e6 < digital.bw < 20e6 and digital.duty_cycle > 0.9
    assert abs(wifi.fc - 5745e6) < 2e6 and "Wi-Fi" in wifi.label
    assert 0.1 < wifi.duty_cycle < 0.75


def test_scan_of_noise_reports_nothing():
    res = scan(FakeRadio([]), ranges=BAND)
    assert res.detections == [] and res.candidates == []


def test_wifi_and_noise_are_never_called_analog_video():
    for seed in range(6):
        scene = [Emitter(5745e6, "ofdm", power_db=-65.0, bw=16.6e6, duty=0.3 + 0.1 * seed, burst_s=0.5e-3),
                 Emitter(5690e6, "ofdm", power_db=-75.0, bw=36e6, duty=0.5, burst_s=1e-3)]
        res = scan(FakeRadio(scene, seed=seed), ranges=BAND)
        assert not [d for d in res.detections if d.kind == KIND_ANALOG], seed


def test_narrowband_carriers_are_left_out_unless_asked_for():
    scene = [Emitter(5700e6, "cw", power_db=-80.0)]
    res = scan(FakeRadio(scene), ranges=BAND)
    assert res.detections == []
    assert any("narrowband" in r["reason"] for r in res.rejected)
    res = scan(FakeRadio(scene), ranges=BAND, include_narrowband=True)
    assert len(res.detections) == 1
    d = res.detections[0]
    assert d.kind == KIND_OTHER and d.details.get("narrowband") and abs(d.fc - 5700e6) < 0.3e6


def test_scan_progress_stages():
    stages = []
    scan(FakeRadio([Emitter(5732e6, "ntsc", power_db=-60.0)]), ranges=BAND,
         progress=lambda stage, frac, spec: stages.append((stage, frac)))
    names = [s for s, _ in stages]
    assert names[0] == "sweep" and names[-1] == "done" and "classify" in names
    assert stages[-1][1] == 1.0


def test_on_detection_announces_video_before_the_scan_is_over():
    scene = [Emitter(5745e6, "ofdm", power_db=-70.0, bw=16.6e6, duty=0.4, burst_s=0.3e-3),
             Emitter(5800e6, "ntsc", power_db=-85.0)]
    seen = []
    res = scan(FakeRadio(scene), ranges=BAND, on_detection=seen.append)
    assert seen and seen[0].kind == KIND_ANALOG                 # wide and continuous goes first
    assert {id(d) for d in res.detections} <= {id(d) for d in seen}


def test_recorded_scan_replays_identically(tmp_path):
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-60.0)])
    live = scan(RecordingRadio(radio, str(tmp_path)), ranges=BAND)
    replay = scan(ReplaySource(str(tmp_path)), ranges=BAND)
    assert len(replay.detections) == len(live.detections) == 1
    a, b = live.detections[0], replay.detections[0]
    assert b.kind == KIND_ANALOG and b.channel == "R3"
    assert abs(a.fc - b.fc) < 1e3 and abs(a.snr_db - b.snr_db) < 0.1


@pytest.mark.skipif(not os.path.isdir(RECORDED_SCAN), reason="recordings/sweep_live1 not present")
def test_replay_of_live_scan_finds_the_test_transmitter():
    res = scan(ReplaySource(RECORDED_SCAN))
    assert res.detections and res.detections[0].kind == KIND_ANALOG
    d = res.detections[0]
    assert d.standard == "NTSC" and d.channel == "R3"
    assert abs(d.fc - 5732e6) < 1e6
    assert len([x for x in res.detections if x.kind == KIND_ANALOG]) == 1
