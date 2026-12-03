"""Confirming and classifying a candidate from one centred capture."""
import numpy as np
import pytest

from fpvscan.classify import (Measurement, capture_params, classify, classify_ex, drop_aliases, measure,
                              merge_detections, _detection)
from fpvscan.detect import Candidate
from fpvscan.types import Detection, KIND_ANALOG, KIND_DIGITAL, KIND_OTHER

try:
    from test_scan_fakes import (NOISE_DBFS_HZ, Emitter, FakeRadio, burst_gate, capture_of, fm_video, load_fixture,
                                 noise, ofdm_like)
except ImportError:
    from tests.test_scan_fakes import (NOISE_DBFS_HZ, Emitter, FakeRadio, burst_gate, capture_of, fm_video,
                                       load_fixture, noise, ofdm_like)

N = 1 << 19
FS = 20e6


def cand(fc, bw=6e6, power_db=-60.0, continuous=True, duty_hint=1.0) -> Candidate:
    floor_dbhz = NOISE_DBFS_HZ
    return Candidate(fc=fc, bw=bw, f_lo=fc - bw / 2, f_hi=fc + bw / 2, power_db=power_db,
                     snr_db=power_db - (floor_dbhz + 10 * np.log10(bw)), peak_db=20.0,
                     floor_db=floor_dbhz + 10 * np.log10(90e3), floor_dbhz=floor_dbhz,
                     continuous=continuous, duty_hint=duty_hint, peak_power_db=power_db + 6,
                     details={"sweep_gain": 58.0})


def test_capture_params_follow_bandwidth():
    assert capture_params(6e6)[0] == 20e6
    assert capture_params(17e6)[0] == 30.72e6
    assert capture_params(40e6)[0] == 61.44e6
    for bw in (1e6, 17e6, 40e6):
        fs, abw, n = capture_params(bw)
        assert abw < fs and n / fs > 0.015             # at least 15 ms: one video field


def test_measure_real_ntsc_capture():
    cap = load_fixture("scan_ntsc_5732_20M")
    m = measure(cap, bw_hint=6e6)
    assert m.present and m.analog and not m.weak and m.standard == "NTSC"
    assert m.duty > 0.95 and m.envelope_cv < 0.3
    assert abs(m.carrier_hz - 5732e6) < 0.5e6
    d = _detection(m)
    assert d.kind == KIND_ANALOG and d.channel == "R3" and d.standard == "NTSC"
    assert abs(d.fc - 5732e6) < 0.5e6 and 4e6 < d.bw < 9e6


def test_measure_real_wifi_burst_is_bursty_other():
    m = measure(load_fixture("scan_wifi_5200_20M"), bw_hint=17e6)
    assert m.present and not m.analog
    assert m.duty < 0.75
    d = _detection(m)
    assert d.kind == KIND_OTHER and "Wi-Fi" in d.label and d.standard is None


def test_measure_noise_is_absent():
    for seed in range(5):
        m = measure(capture_of(noise(N, 30, seed=seed)), bw_hint=6e6)
        assert not m.present, seed


def test_measure_video_with_multipath_amplitude_ripple_is_still_continuous():
    # Seen on the air: frequency-selective multipath turns the FM into several
    # dB of amplitude modulation. It must not read as a bursty signal.
    x = fm_video(N, FS)
    inst = np.angle(x[1:] * np.conj(x[:-1])) * FS / (2 * np.pi)
    ripple = 1.0 + 0.45 * np.concatenate(([0.0], inst)) / 3e6
    m = measure(capture_of(x * ripple * 300 + noise(N, 10)), bw_hint=6e6)
    assert m.present and m.duty > 0.95 and m.analog


def test_measure_video_two_megahertz_off_centre():
    k = np.arange(N)
    x = fm_video(N, FS) * np.exp(2j * np.pi * 2.0e6 / FS * k) * 300 + noise(N, 10)
    cap = capture_of(x, fc=5730e6)
    m = measure(cap, bw_hint=6e6)
    assert m.analog and not m.off_centre
    assert abs(m.carrier_hz - 5732e6) < 0.4e6


def test_measure_weak_video_tier():
    # carrier-to-noise around 0 dB in 20 MHz: no picture, but sync still there
    hits = 0
    for seed in range(6):
        x = fm_video(N, FS, t0=0.01 * seed) * 100 + noise(N, 100 * 10 ** (1 / 20), seed=seed)
        m = measure(capture_of(x), bw_hint=6e6)
        hits += bool(m.present and m.analog)
        if m.present and m.analog:
            assert _detection(m).standard == "NTSC"
    assert hits >= 4


def test_continuous_ofdm_is_probable_digital_video():
    rng = np.random.default_rng(2)
    x = ofdm_like(N, FS, 10e6, rng) * 200 + noise(N, 10)
    m = measure(capture_of(x), bw_hint=10e6)
    d = _detection(m)
    assert d.kind == KIND_DIGITAL and "Probable" in d.label
    assert 8.5e6 < d.bw < 11e6 and d.duty_cycle > 0.95
    assert d.confidence <= 0.6                         # a heuristic, and says so


def test_constant_envelope_data_signal_is_other():
    rng = np.random.default_rng(3)
    bits = rng.integers(0, 2, N // 40 + 1).repeat(40)[:N] * 2 - 1
    x = 200 * np.exp(1j * 2 * np.pi * np.cumsum(bits * 1.5e6) / FS) + noise(N, 10)
    d = _detection(measure(capture_of(x), bw_hint=5e6))
    assert d.kind == KIND_OTHER and d.standard is None


def test_carrier_is_flagged_narrowband():
    x = 200 * np.exp(2j * np.pi * 0.0131 * np.arange(N)) + noise(N, 10)
    m = measure(capture_of(x), bw_hint=1e6)
    d = _detection(m)
    assert d.kind == KIND_OTHER and d.details.get("narrowband")
    assert m.line_fraction > 0.8 and d.bw < 0.5e6


def test_classify_confirms_real_signal_and_names_channel():
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-60.0)])
    d = classify(radio, cand(5731.2e6))
    assert isinstance(d, Detection)
    assert d.kind == KIND_ANALOG and d.channel == "R3" and d.standard == "NTSC"
    assert abs(d.fc - 5732e6) < 0.5e6
    assert abs(d.power_db - (-60.0)) < 3.0             # same reference as the sweep


def test_classify_rejects_a_ghost():
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-60.0)])
    det, info = classify_ex(radio, cand(5793.5e6, bw=3e6, power_db=-95.0))
    assert det is None
    assert "noise" in info["reason"] or "neighbouring" in info["reason"]
    assert classify(radio, cand(5793.5e6, bw=3e6, power_db=-95.0)) is None


def test_classify_recentres_on_a_badly_centred_candidate():
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-60.0)])
    d = classify(radio, cand(5727.5e6, bw=4e6))        # 4.5 MHz off the carrier
    assert d is not None and d.kind == KIND_ANALOG
    assert abs(d.fc - 5732e6) < 0.6e6
    assert len(radio.captures) >= 2                    # it took a second, centred capture


def test_classify_backs_off_when_the_capture_clips():
    radio = FakeRadio([Emitter(5732e6, "ntsc", power_db=-40.0)])
    d = classify(radio, cand(5732e6, power_db=-70.0))  # the sweep underestimated it by 30 dB
    assert d is not None and d.kind == KIND_ANALOG
    gains = [g for _, _, _, g in radio.captures]
    assert len(gains) >= 2 and gains[-1] < gains[0]


def test_digital_needs_continuity_in_sweep_and_second_look():
    scene = [Emitter(5700e6, "ofdm", power_db=-70.0, bw=10e6)]
    radio = FakeRadio(scene)
    d = classify(radio, cand(5700e6, bw=10e6, power_db=-70.0))
    assert d.kind == KIND_DIGITAL
    assert len(radio.captures) == 2                    # confirmed with a second look
    # the same signal, but the sweep only saw it in bursts: not called a video link
    d = classify(FakeRadio(scene), cand(5700e6, bw=10e6, power_db=-70.0, continuous=False, duty_hint=0.3))
    assert d.kind == KIND_OTHER and d.duty_cycle < 0.75


def test_weak_unclassifiable_signal_is_dropped():
    radio = FakeRadio([Emitter(5700e6, "ofdm", power_db=-104.0, bw=5e6)])   # a few dB over the floor
    det, info = classify_ex(radio, cand(5700e6, bw=5e6, power_db=-104.0))
    assert det is None


def test_merge_detections_keeps_the_better_of_overlapping_pair():
    a = Detection(fc=5732.0e6, bw=6e6, power_db=-60, snr_db=40, kind=KIND_ANALOG, confidence=0.9)
    b = Detection(fc=5733.5e6, bw=8e6, power_db=-58, snr_db=42, kind=KIND_OTHER, confidence=0.9)
    c = Detection(fc=5800.0e6, bw=6e6, power_db=-80, snr_db=20, kind=KIND_OTHER, confidence=0.7)
    out = merge_detections([b, c, a])
    assert len(out) == 2
    assert out[0] is a and c in out


def test_drop_aliases_of_a_strong_video():
    def video(fc, power, std="NTSC", fs=20.0):
        return Detection(fc=fc, bw=6e6, power_db=power, snr_db=power + 120, kind=KIND_ANALOG, standard=std,
                         details={"capture_fs_msps": fs})
    strong = video(5732.0e6, -40.0)
    alias = video(5772.3e6, -85.0)                 # 2 x 20 MHz away, 45 dB down, same standard
    second = video(5800.0e6, -85.0)                # weak, but not a multiple of the sample rate away
    close = video(5752.5e6, -45.0)                 # 20 MHz away but nearly as strong: a real transmitter
    pal = video(5692.0e6, -85.0, std="PAL")        # different standard: cannot be an alias
    wifi = Detection(fc=5752.0e6, bw=17e6, power_db=-90, snr_db=10, kind=KIND_OTHER, details={"capture_fs_msps": 20.0})
    kept, dropped = drop_aliases([strong, alias, second, close, pal, wifi])
    assert dropped == [alias]
    assert kept == [strong, second, close, pal, wifi]


def test_measure_follows_the_skirt_to_the_neighbouring_signal():
    # The capture is centred 6.5 MHz above a strong video signal: what is at the
    # centre is only its skirt, and the measurement must say so.
    k = np.arange(N)
    x = fm_video(N, FS) * np.exp(-2j * np.pi * 6.5e6 / FS * k) * 400 + noise(N, 10)
    m = measure(capture_of(x, fc=5738.5e6), bw_hint=2e6)
    assert m.present and m.off_centre
    assert abs(m.fc - 5732e6) < 1.5e6 and m.bw > 3e6


def test_measurement_defaults():
    m = Measurement(present=False, reason="x")
    assert not m.analog and m.probe is None
