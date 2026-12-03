"""SimRadio, the emitters and the default scene. No hardware, no recordings."""
import time

import numpy as np
import pytest
from scipy import signal

from fpvscan.probe import probe_video
from fpvscan.synth import (BluetoothEmitter, CarrierEmitter, FrontEnd, OfdmLinkEmitter, SimRadio,
                           VideoEmitter, WifiEmitter, default_scene, fm_demodulate,
                           frames_in_capture, gain_range, make_emitter_capture,
                           make_noise_capture, make_video_capture, measure_video,
                           occupied_bandwidth, oracle_decode, video_scene)
from fpvscan.types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER, Capture, RadioSource


def rms(x):
    return float(np.sqrt(np.mean(np.abs(x) ** 2)))


def tone_amplitude(iq, fs, f0, half_width=40e3):
    """Amplitude of a narrow spectral line near f0."""
    n = len(iq)
    spec = np.fft.fft(iq * np.hanning(n)) / (n * 0.5)
    f = np.fft.fftfreq(n, 1 / fs)
    sel = np.abs(f - f0) < half_width
    return float(np.sqrt(np.sum(np.abs(spec[sel]) ** 2) / 1.5))


# --------------------------------------------------------------------------- #
# protocol and bookkeeping
# --------------------------------------------------------------------------- #
def test_simradio_is_a_radio_source():
    r = SimRadio(seed=0)
    assert isinstance(r, RadioSource)
    cap = r.capture(5732e6, 20e6, 18e6, 1 << 16)
    assert isinstance(cap, Capture)
    assert cap.iq.dtype == np.complex64 and len(cap.iq) == 1 << 16
    assert cap.fc == 5732e6 and cap.fs == 20e6 and cap.bw == 18e6
    assert cap.duration == pytest.approx((1 << 16) / 20e6)
    assert np.all(cap.iq.real == np.round(cap.iq.real))            # whole ADC counts
    r.close()
    with SimRadio(scene=[]) as r2:
        assert len(r2.truth()) == 0


def test_limits_are_enforced():
    r = SimRadio(scene=[])
    cap = r.capture(7e9, 100e6, 80e6, 1 << 23, gain=30)
    assert cap.fc == r.limits.fc_max and cap.fs == r.limits.fs_max and cap.bw == r.limits.bw_max
    assert len(cap.iq) == r.limits.max_samples
    assert len(r.capture(1e9, 20e6, 18e6, 10, gain=30).iq) == 1024
    assert r.capture(5.8e9, 20e6, 18e6, 2048, gain=90).gain == 62.0
    assert r.capture(2.4e9, 20e6, 18e6, 2048, gain=90).gain == 71.0
    assert gain_range(1.2e9) == (0.0, 73.0)


def test_same_seed_same_samples():
    a = SimRadio(seed=7).capture(5732e6, 20e6, 18e6, 1 << 17, gain=45)
    b = SimRadio(seed=7).capture(5732e6, 20e6, 18e6, 1 << 17, gain=45)
    c = SimRadio(seed=8).capture(5732e6, 20e6, 18e6, 1 << 17, gain=45)
    assert np.array_equal(a.iq, b.iq)
    assert not np.array_equal(a.iq, c.iq)
    big_a = SimRadio(seed=7).capture(5400e6, 20e6, 18e6, 1 << 19, gain=45)   # parallel noise path
    big_b = SimRadio(seed=7).capture(5400e6, 20e6, 18e6, 1 << 19, gain=45)
    assert np.array_equal(big_a.iq, big_b.iq)


def test_simulated_time_and_realtime_mode():
    r = SimRadio(seed=1)
    n = 3 << 18
    r.capture(5732e6, 20e6, 18e6, n, gain=46)
    t1 = r.last_capture_time
    r.capture(5732e6, 20e6, 18e6, n, gain=46, fresh=False)
    t2 = r.last_capture_time
    # consecutive bursts are spaced by the USB transfer time (32 MB/s), not by the capture length
    assert t2 - t1 == pytest.approx(4 * n / 32e6, rel=1e-6)
    r.capture(5732e6, 20e6, 18e6, n, gain=46, fresh=True)
    assert r.last_capture_time - t2 == pytest.approx(4 * n / 32e6 + 0.045, rel=1e-6)
    # the picture on the air moves on between captures
    em = r.scene[0]
    assert em.frame_at(t2) > em.frame_at(t1)
    assert not np.array_equal(em.reference_picture(t1), em.reference_picture(t2))
    # realtime mode takes about as long as the real radio would
    rt = SimRadio(scene=[], realtime=True)
    rt.capture(5.5e9, 20e6, 18e6, 1 << 16, gain=40)
    t0 = time.perf_counter()
    rt.capture(5.5e9, 20e6, 18e6, 1 << 18, gain=40, fresh=False)
    dt = time.perf_counter() - t0
    assert 0.8 * 4 * (1 << 18) / 32e6 < dt < 4 * (1 << 18) / 32e6 + 0.05


# --------------------------------------------------------------------------- #
# receiver model
# --------------------------------------------------------------------------- #
def test_noise_floor_level_and_shape():
    r = SimRadio(scene=[], seed=2)
    hi = r.capture(5500e6, 20e6, 18e6, 1 << 19, gain=62)
    assert rms(hi.iq) == pytest.approx(27.2, rel=0.08)             # measured on the Pluto: 27.2
    assert rms(hi.iq) == pytest.approx(r.noise_rms(), rel=0.05)
    assert not hi.clipped
    lo = r.capture(5500e6, 20e6, 18e6, 1 << 19, gain=0)
    assert rms(lo.iq) == pytest.approx(6.5, rel=0.1)               # ADC noise floor
    mid = r.capture(5500e6, 20e6, 18e6, 1 << 19, gain=50)
    assert rms(lo.iq) < rms(mid.iq) < rms(hi.iq)

    def edge_over_centre(cap):
        f, p = signal.welch(cap.iq, fs=cap.fs, nperseg=1024, return_onesided=False, detrend=False)
        centre = p[np.abs(f) < 0.1 * cap.fs].mean()
        edge = p[np.abs(f) > 0.47 * cap.fs].mean()
        return 10 * np.log10(edge / centre)

    assert edge_over_centre(hi) == pytest.approx(-4.6, abs=1.5)    # measured on the Pluto: -4.6 dB
    assert edge_over_centre(lo) > 10.0                             # ADC noise rises towards the edge
    wide = r.capture(5900e6, 61.44e6, 56e6, 1 << 19, gain=62)
    assert 1.3 < rms(wide.iq) / rms(hi.iq) < 2.0                   # more bandwidth, more noise


def test_dc_spur():
    r = SimRadio(scene=[], seed=3)
    cap = r.capture(5500e6, 20e6, 18e6, 1 << 20, gain=30)
    assert abs(cap.iq.mean()) == pytest.approx(0.2, abs=0.08)
    quiet = SimRadio(scene=[], seed=3, frontend=FrontEnd(dc_counts=0.0))
    assert abs(quiet.capture(5500e6, 20e6, 18e6, 1 << 20, gain=30).iq.mean()) < 0.05
    loud = SimRadio(scene=[], seed=3, frontend=FrontEnd(dc_counts=20.0)).capture(5500e6, 20e6, 18e6, 1 << 16, gain=30)
    f, p = signal.welch(loud.iq, fs=20e6, nperseg=4096, return_onesided=False, detrend=False)
    assert abs(f[np.argmax(p)]) < 1.0                              # the spike is exactly at the LO


def test_power_scale_gain_and_clipping():
    fe = FrontEnd()
    assert fe.amplitude(-56.0, 47.0) == pytest.approx(500.0, rel=0.05)   # the real test transmitter
    scene = [CarrierEmitter(fc=5800.5e6, power_dbm=-56.0)]
    r = SimRadio(scene, seed=4)
    a40 = tone_amplitude(r.capture(5800e6, 20e6, 18e6, 1 << 16, gain=40).iq, 20e6, 0.5e6)
    a46 = tone_amplitude(r.capture(5800e6, 20e6, 18e6, 1 << 16, gain=46).iq, 20e6, 0.5e6)
    assert a40 == pytest.approx(fe.amplitude(-56, 40), rel=0.05)
    assert a46 / a40 == pytest.approx(2.0, rel=0.03)
    hot = r.capture(5800e6, 20e6, 18e6, 1 << 16, gain=62)
    assert hot.clipped
    assert np.abs(hot.iq.real).max() <= 2048 and np.abs(hot.iq.imag).max() <= 2048
    auto = r.capture(5800e6, 20e6, 18e6, 1 << 16)                   # gain=None: auto-ranging
    assert not auto.clipped
    assert 300 < np.percentile(np.abs(auto.iq.real), 99.9) < 800
    # nothing on the air: the gain goes to the top of the range for that band
    empty = SimRadio(scene=[], seed=4)
    assert empty.capture(5400e6, 20e6, 18e6, 1 << 14).gain == 62.0
    assert empty.capture(2400e6, 20e6, 18e6, 1 << 14).gain == 71.0


def test_band_edge_rolloff_and_aliases():
    """An emitter near the band edge is attenuated; one just outside Nyquist folds
    back in, attenuated more; one well outside disappears."""
    fe = FrontEnd()
    fs, bw, fc = 61.44e6, 56e6, 5700e6
    amp = fe.amplitude(-50.0, 30.0)

    def seen(offset, look_at):
        r = SimRadio([CarrierEmitter(fc=fc + offset, power_dbm=-50.0)], seed=5)
        return tone_amplitude(r.capture(fc, fs, bw, 1 << 17, gain=30).iq, fs, look_at, 60e3)

    assert seen(2e6, 2e6) == pytest.approx(amp, rel=0.05)
    assert seen(25e6, 25e6) == pytest.approx(amp * fe.total_gain(25e6, fs, bw), rel=0.08)
    assert seen(25e6, 25e6) < 0.85 * amp
    # 33 MHz is beyond fs/2 = 30.72 MHz: it shows up at 33 - 61.44 = -28.44 MHz
    alias = seen(33e6, 33e6 - fs)
    assert alias == pytest.approx(amp * fe.total_gain(33e6, fs, bw), rel=0.1)
    assert 0.02 * amp < alias < 0.3 * amp
    # 45 MHz away is gone
    r = SimRadio([CarrierEmitter(fc=fc + 45e6, power_dbm=-50.0)], seed=5)
    cap = r.capture(fc, fs, bw, 1 << 17, gain=30)
    assert rms(cap.iq) == pytest.approx(r.noise_rms(), rel=0.1)
    # a strong video transmitter centred beyond the band edge still puts energy into the hop:
    # its near skirt directly at the upper edge, and a folded image at the lower edge
    rv = SimRadio(video_scene("NTSC", "bars", fc=fc + 35e6, power_dbm=-42.0), seed=5)
    capv = rv.capture(fc, fs, bw, 1 << 18, gain=30)
    assert rms(capv.iq) > 1.5 * rv.noise_rms()
    empty = SimRadio([], seed=5).capture(fc, fs, bw, 1 << 18, gain=30)
    f, p_sig = signal.welch(capv.iq, fs=fs, nperseg=1024, return_onesided=False, detrend=False)
    _, p_ref = signal.welch(empty.iq, fs=fs, nperseg=1024, return_onesided=False, detrend=False)
    upper = (f > 26e6) & (f < 30e6)
    lower = (f > -30e6) & (f < -26e6)                      # the carrier folds to 35 - 61.44 = -26.4 MHz
    middle = np.abs(f) < 10e6
    assert p_sig[lower].mean() > 4.0 * p_ref[lower].mean()
    assert p_sig[upper].mean() > 1.2 * p_ref[upper].mean()
    assert p_sig[middle].mean() == pytest.approx(p_ref[middle].mean(), rel=0.2)


def test_echo_is_tied_to_the_transmitter():
    """The multipath notch stays at the same RF frequency wherever the receiver tunes."""
    em = VideoEmitter(fc=5732e6, power_dbm=-56.0, standard="NTSC", pattern="bars", multipath_amp=0.3)
    out = []
    for lo in (5732e6, 5737e6):
        r = SimRadio([em], seed=6, frontend=FrontEnd(adc_noise_scale=0.0, n0_dbm_hz=-250.0))
        cap = r.capture(lo, 30.72e6, 28e6, 1 << 18, gain=46)
        d = fm_demodulate(cap.iq, cap.fs) + (lo - 5732e6)               # frequency relative to 5732 MHz
        env = np.abs(cap.iq)
        low = env[(d > -3.2e6) & (d < -2.2e6)].mean()                   # around the sync tips
        high = env[(d > 0.8e6) & (d < 1.8e6)].mean()
        out.append(high / low)
    assert out[0] > 1.25
    assert out[1] == pytest.approx(out[0], rel=0.12)


# --------------------------------------------------------------------------- #
# emitters
# --------------------------------------------------------------------------- #
def test_default_scene_contents():
    scene = default_scene()
    truth = [e.truth() for e in scene]
    analog = [t for t in truth if t["kind"] == KIND_ANALOG]
    assert {t["standard"] for t in analog} == {"NTSC", "PAL"}
    ntsc = next(t for t in analog if t["standard"] == "NTSC")
    pal = next(t for t in analog if t["standard"] == "PAL")
    assert ntsc["fc"] == 5732e6                                      # Raceband 3
    assert abs(pal["fc"] - ntsc["fc"]) > 60e6 and 5645e6 <= pal["fc"] <= 5945e6
    assert any(t["kind"] == KIND_DIGITAL and 5325e6 < t["fc"] < 5975e6 for t in truth)
    assert any(isinstance(e, WifiEmitter) and 5325e6 < e.fc < 5975e6 for e in scene)
    assert any(2360e6 < t["fc"] < 2520e6 for t in truth)
    assert all(t["kind"] in (KIND_ANALOG, KIND_DIGITAL, KIND_OTHER) for t in truth)
    # emitters do not overlap each other inside the 5.8 GHz band
    five = sorted((t["fc"], t["bw"]) for t in truth if t["fc"] > 5e9)
    for (f1, b1), (f2, b2) in zip(five, five[1:]):
        assert f2 - f1 > 0.5 * (b1 + b2)
    assert SimRadio().truth() == truth


@pytest.mark.parametrize("fc,std", [(5732e6, "NTSC"), (5865e6, "PAL")])
def test_video_through_the_radio_is_video(fc, std):
    r = SimRadio(seed=9)
    cap = r.capture(fc, 20e6, 18e6, 1 << 18)
    assert not cap.clipped
    p = probe_video(cap)
    assert p.is_video and p.standard == std and p.polarity == 1
    m = measure_video(cap)
    assert m["valid"] and m["envelope_cv"] < 0.2
    nominal = 15734.264 if std == "NTSC" else 15625.0
    em = next(e for e in r.scene if e.fc == fc)
    assert m["line_rate"] == pytest.approx(nominal * (1 + em.clock_ppm * 1e-6), rel=3e-6)


@pytest.mark.parametrize("fc,std", [(5732e6, "NTSC"), (5865e6, "PAL")])
def test_picture_survives_the_radio(fc, std):
    """Scene -> FM -> receiver model -> FM demodulation -> timing-aided decode gives the picture back."""
    r = SimRadio(seed=10)
    em = next(e for e in r.scene if e.fc == fc)
    cap = r.capture(fc, 20e6, 18e6, 1 << 21)
    ts = r.last_capture_time + em.time_offset
    f0 = em.encoder.frame_index(ts, em.clock_ppm)
    comp = fm_demodulate(cap.iq, cap.fs).astype(np.float64) / em.hz_per_ire + em.encoder.mean_level(f0)
    frames = frames_in_capture(std, len(cap.iq), cap.fs, t0=ts, clock_ppm=em.clock_ppm)
    frame = frames[1][0]                                             # first complete frame
    img = oracle_decode(comp, cap.fs, std, t0=ts, frame=frame, ppm=em.clock_ppm, colour=False)[:, :, 0]
    ref = em.encoder.reference_picture(frame).astype(float).mean(axis=2)
    assert np.corrcoef(img.astype(float).ravel(), ref.ravel())[0, 1] > 0.92
    other = em.encoder.reference_picture(frame + 30).astype(float).mean(axis=2)
    assert not np.array_equal(ref, other)


def test_non_video_emitters_are_not_video():
    caps = {
        "noise": make_noise_capture(duration=0.01),
        "carrier": make_emitter_capture(CarrierEmitter(fc=5.8e9), f_off=1.3e6, duration=0.01),
        "wifi": make_emitter_capture(WifiEmitter(fc=5.8e9, duty_cycle=0.3), duration=0.02),
        "link20": make_emitter_capture(OfdmLinkEmitter(fc=5.8e9, bandwidth=20e6), fs=30.72e6, duration=0.01),
        "link10": make_emitter_capture(OfdmLinkEmitter(fc=5.8e9, bandwidth=10e6), duration=0.01),
        "bluetooth": make_emitter_capture(BluetoothEmitter(fc=2441e6), duration=0.03),
    }
    for name, cap in caps.items():
        p = probe_video(cap)
        assert not p.is_video, name
        assert p.score < 0.2, name
    r = SimRadio(seed=11)
    for fc in (5500e6, 5800e6, 5600e6, 2437e6, 5400e6):
        assert not probe_video(r.capture(fc, 20e6, 18e6, 1 << 18)).is_video, fc


def test_video_is_recognised_across_conditions():
    for std in ("NTSC", "PAL"):
        for kwargs in (dict(snr_db=30), dict(snr_db=12), dict(snr_db=25, polarity=-1),
                       dict(snr_db=25, clock_ppm=-60.0, carrier_offset_hz=400e3),
                       dict(snr_db=25, fs=12e6), dict(snr_db=25, pattern="animated", multipath_amp=0.25)):
            kw = dict(pattern="geometry", fs=20e6, duration=0.012)
            kw.update(kwargs)
            cap = make_video_capture(std, **kw)
            p = probe_video(cap)
            assert p.is_video and p.standard == std, (std, kwargs, p)
            assert p.polarity == kw.get("polarity", 1), (std, kwargs)


def test_wifi_emitter_statistics():
    em = WifiEmitter(fc=5.5e9, bandwidth=20e6, duty_cycle=0.25)
    rng = np.random.default_rng(0)
    x = em.render(0.0, 1 << 22, 20e6, 0.0, rng)                      # 210 ms
    on = np.abs(signal.fftconvolve(np.abs(x) ** 2, np.ones(64) / 64, mode="same")) > 0.02
    assert 0.12 < on.mean() < 0.4                                    # duty cycle about as asked
    edges = np.flatnonzero(np.diff(on.astype(np.int8)) != 0)
    assert len(edges) > 40                                           # many separate bursts
    burst = x[on]
    assert 7.0 < 10 * np.log10(np.max(np.abs(burst) ** 2) / np.mean(np.abs(burst) ** 2)) < 14.0   # OFDM crest factor
    assert 14e6 < occupied_bandwidth(burst, 20e6, 0.98) < 18.5e6
    # 40 MHz channel, off centre in a wide capture
    wide = WifiEmitter(fc=5.5e9, bandwidth=40e6, duty_cycle=0.9).render(0.0, 1 << 18, 61.44e6, 5e6, rng)
    f, p = signal.welch(wide, fs=61.44e6, nperseg=2048, return_onesided=False, detrend=False)
    centroid = np.sum(f * p) / np.sum(p)
    assert centroid == pytest.approx(5e6, abs=1.5e6)


def test_digital_link_emitter_statistics():
    rng = np.random.default_rng(0)
    for bw, fs in ((10e6, 20e6), (20e6, 30.72e6), (40e6, 61.44e6)):
        em = OfdmLinkEmitter(fc=5.8e9, bandwidth=bw)
        x = em.render(0.01, 1 << 18, fs, 0.0, rng)
        env = np.abs(x)
        assert np.mean(np.abs(x) ** 2) == pytest.approx(1.0, rel=0.05)
        assert env.std() / env.mean() == pytest.approx(0.52, abs=0.04)       # Gaussian-like, never off
        assert np.mean(signal.fftconvolve(env ** 2, np.ones(256) / 256, mode="same") > 0.2) > 0.99
        assert occupied_bandwidth(x, fs, 0.99) == pytest.approx(0.9 * bw, rel=0.08)
    gappy = OfdmLinkEmitter(fc=5.8e9, bandwidth=10e6, duty_cycle=0.7).render(0.0, 1 << 20, 20e6, 0.0, rng)
    assert np.mean(np.abs(gappy) > 0) == pytest.approx(0.7, abs=0.03)
    assert OfdmLinkEmitter(fc=1.0).kind == KIND_DIGITAL


def test_bluetooth_emitter_hops():
    em = BluetoothEmitter(fc=2441e6, activity=1.0)
    rng = np.random.default_rng(0)
    fs = 61.44e6
    x = em.render(0.0, 1 << 21, fs, 0.0, rng)                        # 34 ms: about 55 slots
    assert np.abs(x).max() == pytest.approx(1.0, abs=0.01)           # constant-envelope bursts
    on = np.abs(x) > 0.5
    assert 0.25 < on.mean() < 0.65                                   # 366 us of every 625 us, when in band
    # energy lands on many different 1 MHz channels
    seg = 1 << 14
    peaks = set()
    for i in range(0, len(x) - seg, seg):
        s = x[i:i + seg]
        if np.mean(np.abs(s)) > 0.8:
            f = np.fft.fftfreq(seg, 1 / fs)[np.argmax(np.abs(np.fft.fft(s)))]
            peaks.add(round(f / 1e6))
    assert len(peaks) >= 8
    # the hop pattern depends on time, not on how the capture is cut
    a = em.render(0.010, 1 << 16, fs, 0.0, np.random.default_rng(1))
    b = em.render(0.010, 1 << 16, fs, 0.0, np.random.default_rng(2))
    assert np.array_equal(np.abs(a) > 0.5, np.abs(b) > 0.5)


def test_scan_hop_shows_what_is_there():
    """A wide hop over the 5.8 GHz emitters: each shows up at its offset, bursts only part of the time."""
    r = SimRadio(seed=12)
    cap = r.capture(5760e6, 61.44e6, 56e6, 1 << 18, gain=40)         # covers 5732 (NTSC) and 5785-5815 edge
    f, p = signal.welch(cap.iq, fs=cap.fs, nperseg=1024, return_onesided=False, detrend=False)
    f = np.fft.fftshift(f)
    p = 10 * np.log10(np.fft.fftshift(p))
    floor = np.median(p)
    ntsc = p[np.abs(f - (5732e6 - 5760e6)) < 1e6].max()
    quiet = p[np.abs(f - 8e6) < 2e6].mean()
    assert ntsc > floor + 25
    assert abs(quiet - floor) < 4
    # the Wi-Fi channel is bursty: max-hold is far above the median over time
    capw = r.capture(5500e6, 61.44e6, 56e6, 1 << 20, gain=40)
    fw, tw, sxx = signal.spectrogram(capw.iq, fs=capw.fs, nperseg=1024, noverlap=0, return_onesided=False,
                                     detrend=False)
    band = np.abs(fw) < 7e6
    power_t = sxx[band].mean(axis=0)
    assert np.max(power_t) > 30 * np.median(power_t)
    # the digital link is on all the time
    capl = r.capture(5800e6, 61.44e6, 56e6, 1 << 19, gain=40)
    fl, tl, sl = signal.spectrogram(capl.iq, fs=capl.fs, nperseg=1024, noverlap=0, return_onesided=False,
                                    detrend=False)
    power_l = sl[np.abs(fl) < 8e6].mean(axis=0)
    assert np.percentile(power_l, 5) > 0.5 * np.median(power_l)


def test_gain_tracking_while_streaming():
    scene = [CarrierEmitter(fc=5800.3e6, power_dbm=-56.0)]
    r = SimRadio(scene, seed=13)
    first = r.capture(5800e6, 20e6, 18e6, 1 << 15)
    assert not first.clipped
    scene[0].power_dbm = -20.0                                        # transmitter comes much closer
    hot = r.capture(5800e6, 20e6, 18e6, 1 << 15, fresh=False)
    assert hot.clipped
    for _ in range(8):
        last = r.capture(5800e6, 20e6, 18e6, 1 << 15, fresh=False)
    assert not last.clipped and last.gain < first.gain
