"""Synthetic composite video and FM: structure, timing, levels, colour, round trips.

No hardware and no recordings needed.
"""
import numpy as np
import pytest
from scipy import signal

from fpvscan.synth import (NTSC, PAL, AudioSubcarrier, CompositeEncoder, active_geometry, awgn,
                           burst_lines, clock_offset, deemphasis_ba, encode_composite, fading,
                           fm_demodulate, fm_modulate, frames_in_capture, frequency_shift,
                           get_standard, half_line_pulses, make_video_capture, measure_video,
                           multipath, oracle_decode, pattern_image, preemphasis_ba,
                           reference_picture, sync_pulses, PATTERNS)

FS = 20e6


# --------------------------------------------------------------------------- #
# standards and patterns
# --------------------------------------------------------------------------- #
def test_standard_constants():
    assert NTSC.lines == 525 and PAL.lines == 625
    assert NTSC.fh == pytest.approx(15734.264, abs=0.01)
    assert NTSC.fsc == pytest.approx(3579545.45, abs=0.01)
    assert NTSC.fsc / NTSC.fh == pytest.approx(227.5, abs=1e-9)          # half-line offset
    assert NTSC.field_rate == pytest.approx(59.94, abs=0.001)
    assert PAL.fh == 15625.0 and PAL.fsc == 4433618.75
    assert PAL.fsc / PAL.fh == pytest.approx(283.75 + 1 / 625, abs=1e-9)  # quarter-line offset + 25 Hz
    assert PAL.field_rate == 50.0
    assert NTSC.active_size == (640, 480) and PAL.active_size == (768, 576)
    assert get_standard("pal") is PAL
    with pytest.raises(ValueError):
        get_standard("SECAM")


def test_patterns_have_the_active_size():
    for std, (w, h) in (("NTSC", (640, 480)), ("PAL", (768, 576))):
        for name in PATTERNS:
            img = pattern_image(name, std, 5)
            assert img.shape == (h, w, 3) and img.dtype == np.uint8
    assert not np.array_equal(pattern_image("animated", "NTSC", 1), pattern_image("animated", "NTSC", 2))
    assert np.array_equal(pattern_image("geometry", "NTSC", 1), pattern_image("geometry", "NTSC", 2))
    bars = pattern_image("bars", "NTSC")
    assert tuple(bars[10, 10]) == (191, 191, 191) and tuple(bars[10, 630]) == (0, 0, 191)


@pytest.mark.parametrize("std,n_eq,n_broad,n_h", [("NTSC", 24, 12, 507), ("PAL", 20, 10, 610)])
def test_vertical_sync_structure(std, n_eq, n_broad, n_h):
    s = get_standard(std)
    w = half_line_pulses(s)
    assert len(w) == 2 * s.lines
    assert int(np.sum(np.isclose(w, s.t_eq))) == n_eq
    assert int(np.sum(w > 20e-6)) == n_broad
    assert int(np.sum(np.isclose(w, s.t_sync))) == n_h
    # horizontal sync only ever starts on a whole line
    assert not np.any(np.isclose(w[1::2], s.t_sync))
    # the second vertical sync starts half a line off the line grid: interlace
    broad = np.flatnonzero(w > 20e-6)
    first_f2 = broad[len(broad) // 2]
    assert (first_f2 - broad[0]) == s.lines              # in half lines: exactly one field
    assert s.lines % 2 == 1


# --------------------------------------------------------------------------- #
# waveform
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_waveform_timing_and_levels(std):
    s = get_standard(std)
    x = encode_composite("white", std, fs=FS, frames=2.3, colour=False)
    m = measure_video(x, FS)
    assert m["valid"]
    assert m["line_rate"] == pytest.approx(s.fh, rel=2e-6)
    assert m["hsync_width"] == pytest.approx(s.t_sync, abs=0.05e-6)
    assert m["hsync_jitter"] < 2e-9
    assert m["field_period"] == pytest.approx(1.0 / s.field_rate, rel=1e-5)
    per_field = 6 if std == "NTSC" else 5
    assert set(m["broad_per_field"]) == {per_field}
    # successive vertical syncs alternate between the line grid and half way between: interlace
    ph = np.array(m["vsync_line_phase"])
    d = np.abs(((ph[1:] - ph[:-1]) % 1.0) - 0.5)
    assert np.all(d < 0.01)
    # levels
    assert x.min() == pytest.approx(s.sync_ire, abs=0.2)
    assert x.max() == pytest.approx(100.0, abs=1.0)
    assert m["sync_depth"] == pytest.approx(-s.sync_ire, abs=1.0)
    black = encode_composite("black", std, fs=FS, frames=0.5, colour=False)
    # the most common level above blanking in a black picture is the setup level
    act = black[int(100.5 * FS / s.fh) + int(30e-6 * FS)]
    assert act == pytest.approx(s.setup_ire, abs=0.2)


@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_active_picture_window(std):
    s = get_standard(std)
    x = encode_composite("white", std, fs=FS, frames=0.5, colour=False)
    line = 99                                                    # 0-based, well inside field 1
    i0 = line * FS / s.fh
    seg = x[int(i0):int(i0 + FS / s.fh)]
    t = (np.arange(len(seg)) + (int(i0) - i0)) / FS
    on = seg > 50.0
    assert t[on][0] == pytest.approx(s.t_active_start, abs=0.15e-6)
    assert t[on][-1] == pytest.approx(s.t_active_end, abs=0.15e-6)
    # lines outside the active picture are blank
    blank_line = s.first_line_f1 - 3
    j0 = blank_line * FS / s.fh
    blank = x[int(j0 + 12e-6 * FS):int(j0 + 60e-6 * FS)]
    assert np.abs(blank).max() < 0.5


@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_colour_burst(std):
    s = get_standard(std)
    n = int(0.6 * s.frame_period * FS)
    colour = encode_composite("black", std, fs=FS, n=n, colour=True).astype(np.float64)
    mono = encode_composite("black", std, fs=FS, n=n, colour=False).astype(np.float64)
    x = colour - mono                                   # chrominance alone
    assert np.abs(x).max() == pytest.approx(s.burst_ire, rel=0.03)
    t = np.arange(n) / FS
    ph = 2 * np.pi * ((s.fsc * t) % 1.0)

    def vector(t_mid, width=1.0e-6):
        """(U, V) of the chrominance around t_mid: least-squares fit of sin and cos."""
        i0, i1 = int(round((t_mid - width / 2) * FS)), int(round((t_mid + width / 2) * FS))
        basis = np.stack([np.sin(ph[i0:i1]), np.cos(ph[i0:i1])], axis=1)
        return np.linalg.lstsq(basis, x[i0:i1], rcond=None)[0]

    bl = set(burst_lines(s).tolist())
    vecs = []
    for line in (60, 61, 62, 63):
        assert line in bl
        t_line = line / s.fh
        uv = vector(t_line + s.t_burst_start + 0.5 * s.burst_cycles / s.fsc)
        vecs.append(uv)
        assert np.hypot(*uv) == pytest.approx(s.burst_ire, rel=0.02)
        # burst gate: nothing before it, nothing after it
        assert np.hypot(*vector(t_line + s.t_burst_start - 1.0e-6, 0.8e-6)) < 0.03 * s.burst_ire
        assert np.hypot(*vector(t_line + s.t_burst_start + s.burst_cycles / s.fsc + 1.0e-6, 0.8e-6)) < 0.03 * s.burst_ire
        # burst position and length, from the raw chrominance
        a = int(t_line * FS)
        seg = np.abs(x[a:a + int(12e-6 * FS)])
        on = np.flatnonzero(seg > 0.5 * s.burst_ire)
        assert (on[-1] - on[0]) / FS == pytest.approx(s.burst_cycles / s.fsc, abs=0.25e-6)
        assert (a + on[0]) / FS - t_line == pytest.approx(s.t_burst_start, abs=0.2e-6)
    ang = [np.degrees(np.arctan2(vv, uu)) % 360 for uu, vv in vecs]
    if std == "NTSC":
        assert all(abs(a - 180.0) < 2.0 for a in ang)             # burst on the -(B-Y) axis
    else:
        assert sorted(round(a / 45) * 45 for a in ang) == [135, 135, 225, 225]   # swinging burst
        assert abs(ang[0] - ang[1]) == pytest.approx(90.0, abs=3.0)              # alternates every line
    # no burst during vertical sync
    assert np.hypot(*vector(2 / s.fh + s.t_burst_start + 0.5 * s.burst_cycles / s.fsc)) < 0.01 * s.burst_ire


def test_subsample_timing_and_clock_error():
    """Line period is not a whole number of samples and scales with the clock error."""
    s = NTSC
    for ppm, t0 in ((0.0, 0.0), (80.0, 1.2345e-3), (-150.0, 0.031)):
        x = encode_composite("grey", "NTSC", fs=FS, n=600000, t0=t0, ppm=ppm, colour=False)
        m = measure_video(x, FS)
        assert m["line_rate"] == pytest.approx(s.fh * (1 + ppm * 1e-6), rel=3e-7)
        starts, widths, _, _ = sync_pulses(x, FS)
        hs = starts[np.abs(widths - s.t_sync) < 0.5e-6]
        # predicted leading-edge times: whole lines of the source clock
        t_edge = (t0 + hs / FS) * (1 + ppm * 1e-6)
        frac = ((t_edge * s.fh + 0.5) % 1.0 - 0.5) / s.fh           # seconds off the line grid
        assert frac.std() < 1e-9                                  # no jitter from the sample grid
        assert abs(frac.mean()) < 10e-9                           # (the threshold method has a few ns of bias)


def test_frames_in_capture_and_frame_index():
    enc = CompositeEncoder("PAL", "animated")
    fr = frames_in_capture("PAL", 2_000_000, FS, t0=0.01)
    assert [f for f, _, _ in fr] == [0, 1, 2]
    assert fr[0][1] == 0 and fr[-1][2] == 2_000_000
    assert fr[1][2] - fr[1][1] == pytest.approx(0.04 * FS, abs=1)
    assert enc.frame_index(0.01) == 0 and enc.frame_index(0.081) == 2
    assert not np.array_equal(enc.reference_picture(0), enc.reference_picture(1))


@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_incremental_frame_tables_match_full_builds(std):
    a = CompositeEncoder(std, "animated")
    a.frame_table(0)
    a.frame_table(1)
    ys_i, cx_i, _ = a.frame_table(41)                  # built from the cached base frame
    ys_f, cx_f, _ = CompositeEncoder(std, "animated").frame_table(41)
    assert np.array_equal(ys_i, ys_f) and np.array_equal(cx_i, cx_f)


# --------------------------------------------------------------------------- #
# picture round trip (timing-aided reference decoder)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_bars_round_trip_colour(std):
    s = get_standard(std)
    x = encode_composite("bars", std, fs=FS, frames=1.05)
    img = oracle_decode(x, FS, std).astype(float)
    ref = reference_picture("bars", std).astype(float)
    assert img.shape == ref.shape
    w, h = s.active_size
    # centre of each of the seven 75 % bars
    for i in range(7):
        xc = int((i + 0.5) * w / 7)
        got = img[h // 3 - 10:h // 3 + 10, xc - 8:xc + 8].reshape(-1, 3).mean(axis=0)
        want = ref[h // 3, xc]
        assert np.abs(got - want).max() < 12, (std, i, got, want)
    assert np.abs(img - ref).mean() < 5.0


@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_geometry_round_trip_field_order_and_position(std):
    s = get_standard(std)
    x = encode_composite("geometry", std, fs=FS, frames=1.05)
    img = oracle_decode(x, FS, std, colour=False)[:, :, 0].astype(float)
    ref = reference_picture("geometry", std).astype(float).mean(axis=2)
    assert np.corrcoef(img.ravel(), ref.ravel())[0, 1] > 0.94
    # a one-row shift (wrong field order) or a few pixels of horizontal offset must score worse
    assert np.corrcoef(img[1:].ravel(), ref[:-1].ravel())[0, 1] < 0.9
    assert np.corrcoef(img[:, 4:].ravel(), ref[:, :-4].ravel())[0, 1] < 0.9
    # the F1 box lights first-field rows only, the F2 box second-field rows only
    c = s.active_size[1] / 12.0
    y0, y1 = round(7.85 * c) + 2, round(8.85 * c) - 2
    f1 = img[y0:y1, round(3.3 * c):round(4.3 * c)].mean(axis=1)
    f2 = img[y0:y1, round(5.7 * c):round(6.7 * c)].mean(axis=1)
    even = (np.arange(y0, y1) % 2) == 0
    assert f1[even].mean() > 180 and f1[~even].mean() < 60
    assert f2[~even].mean() > 180 and f2[even].mean() < 60


def test_arbitrary_image_source():
    rng = np.random.default_rng(4)
    small = rng.integers(0, 256, (12, 16, 3), dtype=np.uint8)
    big = np.kron(small, np.ones((25, 25, 1), np.uint8))          # 300 x 400 blocks
    enc = CompositeEncoder("PAL", big)
    ref = enc.reference_picture()
    assert ref.shape == (576, 768, 3)
    x = enc.render(0.0, int(1.05 * PAL.frame_period * FS), FS)
    img = oracle_decode(x, FS, "PAL").astype(float)
    assert np.corrcoef(img.mean(axis=2).ravel(), ref.astype(float).mean(axis=2).ravel())[0, 1] > 0.97
    # callables are sources too
    enc2 = CompositeEncoder("NTSC", lambda fr: np.full((10, 10, 3), 20 * (fr % 10), np.uint8))
    assert enc2.reference_picture(3).shape == (480, 640, 3) and enc2.reference_picture(3)[0, 0, 0] == 60


def test_active_geometry_matches_the_waveform():
    g = active_geometry("NTSC")
    assert g["first_line_field1"] == 23 and g["first_line_field2"] == 286 and g["lines_per_field"] == 240
    g = active_geometry("PAL")
    assert g["first_line_field1"] == 23 and g["first_line_field2"] == 336 and g["lines_per_field"] == 288
    # picture row 0 is the first active line of field 1; row 1 the first of field 2
    img = np.zeros((576, 768, 3), np.uint8)
    img[0] = 255
    x = encode_composite(img, "PAL", fs=FS, frames=1.0, colour=False)
    line22 = x[int(22 * FS / 15625 + 20e-6 * FS):int(22 * FS / 15625 + 50e-6 * FS)]
    line335 = x[int(335 * FS / 15625 + 20e-6 * FS):int(335 * FS / 15625 + 50e-6 * FS)]
    assert line22.mean() > 90 and abs(line335.mean()) < 2


# --------------------------------------------------------------------------- #
# FM
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("std", ["NTSC", "PAL"])
def test_fm_levels_polarity_and_centre(std):
    s = get_standard(std)
    dev = 5.5e6
    cap = make_video_capture(std, "bars", fs=FS, duration=0.045, audio_hz=None, deviation_hz=dev)
    assert cap.iq.dtype == np.complex64 and len(cap.iq) == int(0.045 * FS)
    assert np.abs(cap.iq).std() / np.abs(cap.iq).mean() < 1e-3      # constant envelope
    m = measure_video(cap)
    kf = dev / s.span_ire
    assert m["sync_depth"] == pytest.approx(-s.sync_ire * kf, rel=0.04)
    assert m["line_rate"] == pytest.approx(s.fh, rel=1e-5)
    assert abs(m["carrier_offset"]) < 40e3                          # AC coupled: carrier at the mean
    # inverted polarity: sync tips at the top
    inv = make_video_capture(std, "bars", fs=FS, duration=0.02, audio_hz=None, polarity=-1)
    i_sync = int((100 / s.fh + 2.0e-6) * FS)                       # inside the sync pulse of line 101
    i_white = int((100 / s.fh + 14e-6) * FS)                       # inside the first (grey) bar
    d_norm = fm_demodulate(cap.iq, FS)
    d_inv = fm_demodulate(inv.iq, FS)
    assert d_norm[i_sync] < -1.5e6 and d_inv[i_sync] > 1.5e6
    assert d_norm[i_white] > d_norm[i_sync] + 3e6 and d_inv[i_white] < d_inv[i_sync] - 3e6
    assert measure_video(-d_inv.astype(np.float64), FS)["hsync_width"] == pytest.approx(s.t_sync, abs=0.1e-6)
    # carrier offset moves the whole thing
    off = make_video_capture(std, "bars", fs=FS, duration=0.045, audio_hz=None, carrier_offset_hz=700e3)
    assert measure_video(off)["carrier_offset"] == pytest.approx(700e3, abs=40e3)


def test_fm_round_trip_picture():
    cap = make_video_capture("NTSC", "geometry", fs=FS, duration=0.04, snr_db=35, clock_ppm=40.0)
    s = NTSC
    em_kf = 5.5e6 / s.span_ire
    enc = CompositeEncoder("NTSC", "geometry")
    comp = fm_demodulate(cap.iq, FS).astype(np.float64) / em_kf + enc.mean_level(0)
    img = oracle_decode(comp, FS, "NTSC", ppm=40.0, colour=False)[:, :, 0].astype(float)
    ref = reference_picture("geometry", "NTSC").astype(float).mean(axis=2)
    assert np.corrcoef(img.ravel(), ref.ravel())[0, 1] > 0.93


def test_audio_subcarrier():
    for f_sub in (6.0e6, 6.5e6):
        cap = make_video_capture("NTSC", "grey", fs=FS, duration=0.03, audio_hz=f_sub, audio_level_hz=300e3)
        m = measure_video(cap)
        assert m[f"subcarrier_{f_sub / 1e6:.1f}"] == pytest.approx(300e3, rel=0.1)
        other = "6.5" if f_sub == 6.0e6 else "6.0"
        assert m[f"subcarrier_{other}"] < 30e3
    x = np.zeros(200000, np.float32)
    iq = fm_modulate(x, FS, 1.0, audio=AudioSubcarrier(6.5e6, 200e3, tone_hz=1e3, tone_dev_hz=50e3))
    d = fm_demodulate(iq, FS)
    f, p = signal.welch(d, fs=FS, nperseg=1 << 15)
    assert abs(f[np.argmax(p)] - 6.5e6) < 60e3                      # the tone wobbles it by +/-50 kHz


def test_preemphasis_response():
    fs = 60e6
    for system, lf, cross in (("625", -11.0, 1.512e6), ("525", -10.0, 0.7616e6)):
        b, a = preemphasis_ba(fs, system)
        w, h = signal.freqz(b, a, worN=[2e3, cross, 12e6], fs=fs)
        db = 20 * np.log10(np.abs(h))
        assert db[0] == pytest.approx(lf, abs=0.1)
        assert db[1] == pytest.approx(0.0, abs=0.25)
        assert db[2] == pytest.approx(3.0, abs=0.4)
        bd, ad = deemphasis_ba(fs, system)
        w, hd = signal.freqz(bd, ad, worN=[2e3, 1e6, 5e6], fs=fs)
        assert np.allclose(np.abs(h[[0]] * hd[[0]]), 1.0, atol=1e-6)
    # pre-emphasis reduces the low-frequency deviation of the modulated signal
    plain = make_video_capture("PAL", "bars", fs=FS, duration=0.02, audio_hz=None)
    pre = make_video_capture("PAL", "bars", fs=FS, duration=0.02, audio_hz=None, preemphasis="625")
    lp = signal.firwin(201, 0.1e6, fs=FS)
    lo_plain = signal.fftconvolve(fm_demodulate(plain.iq, FS), lp, mode="same").std()
    lo_pre = signal.fftconvolve(fm_demodulate(pre.iq, FS), lp, mode="same").std()
    assert lo_pre < 0.45 * lo_plain


# --------------------------------------------------------------------------- #
# impairments
# --------------------------------------------------------------------------- #
def test_impairments():
    rng = np.random.default_rng(0)
    n = 200000
    tone = np.exp(2j * np.pi * 0.01 * np.arange(n)).astype(np.complex64)
    noisy = awgn(tone, 10.0, rng)
    assert 10 * np.log10(1.0 / np.mean(np.abs(noisy - tone) ** 2)) == pytest.approx(10.0, abs=0.2)
    shifted = frequency_shift(tone, FS, 1.0e6)
    f = np.fft.fftfreq(n, 1 / FS)[np.argmax(np.abs(np.fft.fft(shifted)))]
    assert f == pytest.approx(0.01 * FS + 1.0e6, abs=200)
    assert shifted.dtype == np.complex64
    fast = clock_offset(tone, 500.0)
    f2 = np.fft.fftfreq(n, 1 / FS)[np.argmax(np.abs(np.fft.fft(fast * np.hanning(n))))]
    assert f2 == pytest.approx(0.01 * FS * (1 + 500e-6), abs=60)
    fad = fading(tone, FS, 12.0, rate_hz=400.0)
    env = np.abs(fad)
    assert 20 * np.log10(env.max() / env.min()) == pytest.approx(12.0, abs=0.5)
    # an echo makes the amplitude depend on frequency
    lo = np.abs(multipath(np.exp(2j * np.pi * -0.13 * np.arange(n)).astype(np.complex64), FS, 60e-9, 0.3, 0.25)).mean()
    hi = np.abs(multipath(np.exp(2j * np.pi * +0.13 * np.arange(n)).astype(np.complex64), FS, 60e-9, 0.3, 0.25)).mean()
    assert hi > 1.2 * lo


def test_noise_reduces_quality_gracefully():
    """SNR is what it says: lower SNR, noisier demodulated baseband, same structure."""
    clean = make_video_capture("NTSC", "grey", fs=FS, duration=0.02, audio_hz=None)
    ref = fm_demodulate(clean.iq, FS)
    errs = []
    for snr in (40, 25, 15):
        cap = make_video_capture("NTSC", "grey", fs=FS, duration=0.02, audio_hz=None, snr_db=snr)
        measured = 10 * np.log10(500.0 ** 2 / np.mean(np.abs(cap.iq - clean.iq) ** 2))
        assert measured == pytest.approx(snr, abs=0.3)
        lp = signal.firwin(101, 3e6, fs=FS)
        errs.append(signal.fftconvolve(fm_demodulate(cap.iq, FS) - ref, lp, mode="same").std())
    assert errs[0] < errs[1] < errs[2]
    q = make_video_capture("NTSC", "grey", fs=FS, duration=0.005, quantise=True)
    assert np.all(q.iq.real == np.round(q.iq.real)) and np.abs(q.iq.real).max() <= 2048
