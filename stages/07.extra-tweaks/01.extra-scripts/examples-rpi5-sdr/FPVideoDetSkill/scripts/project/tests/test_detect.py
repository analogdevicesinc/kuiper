"""find_candidates on stitched spectra."""
import numpy as np

from fpvscan.detect import Candidate, estimate_floor, find_candidates, frame_psd, low_trace, segments
from fpvscan.types import Spectrum

RBW = 60e3


def make_spectrum(f_lo=5600e6, f_hi=5900e6, floor=-122.0, bumps=(), seed=0, gap=None):
    """Noise-floor spectrum with flat-topped bumps: (centre, width, height_db)."""
    rng = np.random.default_rng(seed)
    f = np.arange(f_lo, f_hi, RBW)
    if gap:
        f = f[(f < gap[0]) | (f >= gap[1])]
    lin = 10 ** (floor / 10) * (1 + 0.06 * rng.standard_normal(len(f)))
    for fc, width, h in bumps:
        lin = lin + 10 ** ((floor + h) / 10) * (np.abs(f - fc) <= width / 2)
    db = 10 * np.log10(np.maximum(lin, 1e-30))
    return Spectrum(freqs=f, psd_db=db, psd_min_db=db.copy(), psd_max_db=db + 3)


def test_noise_only_gives_no_candidates():
    assert find_candidates(make_spectrum()) == []


def test_single_signal_centre_bandwidth_and_snr():
    spec = make_spectrum(bumps=[(5732e6, 6e6, 30.0)])
    cands = find_candidates(spec)
    assert len(cands) == 1
    c = cands[0]
    assert isinstance(c, Candidate)
    assert abs(c.fc - 5732e6) < 0.2e6
    assert 5.4e6 < c.bw < 6.6e6
    assert 27 < c.snr_db < 32
    assert c.continuous
    assert c.f_lo < c.fc < c.f_hi
    assert abs(c.floor_db - (-122.0)) < 1.5


def test_two_signals_sorted_strongest_first():
    spec = make_spectrum(bumps=[(5700e6, 6e6, 12.0), (5800e6, 17e6, 25.0)])
    cands = find_candidates(spec)
    assert [round(c.fc / 1e6) for c in cands] == [5800, 5700]


def test_weak_narrow_bump_ignored_but_strong_narrow_kept():
    spec = make_spectrum(bumps=[(5650e6, 0.3e6, 7.0), (5850e6, 0.3e6, 25.0)])
    cands = find_candidates(spec)
    assert [round(c.fc / 1e6) for c in cands] == [5850]
    assert cands[0].bw < 0.7e6


def test_signal_on_the_skirt_of_a_strong_one_is_split_off():
    # a 45 dB signal with a -30 dB skirt 40 MHz wide, and a 22 dB signal sitting on that skirt
    spec = make_spectrum(bumps=[(5732e6, 6e6, 45.0), (5732e6, 40e6, 15.0), (5746e6, 5e6, 22.0)])
    cands = find_candidates(spec)
    centres = sorted(round(c.fc / 1e6) for c in cands)
    assert 5746 in centres
    assert any(abs(c.fc - 5732e6) < 1e6 for c in cands)
    # the skirt itself is not a candidate
    assert all(abs(c.fc - 5732e6) < 1e6 or abs(c.fc - 5746e6) < 1.5e6 for c in cands)


def test_bursty_signal_flagged_not_continuous():
    spec = make_spectrum(bumps=[(5745e6, 17e6, 15.0)])
    spec.psd_min_db = make_spectrum().psd_db          # nothing in the low-percentile trace
    c = find_candidates(spec)[0]
    assert not c.continuous
    assert c.duty_hint < 0.2


def test_gap_between_ranges_is_not_bridged():
    spec = make_spectrum(f_lo=2400e6, f_hi=2600e6, gap=(2450e6, 2550e6),
                         bumps=[(2449e6, 4e6, 20.0), (2551e6, 4e6, 20.0)])
    assert len(segments(spec.freqs)) == 2
    cands = find_candidates(spec)
    assert len(cands) == 2
    assert all(c.f_hi <= 2450.1e6 or c.f_lo >= 2549.9e6 for c in cands)


def test_supplied_floor_is_used():
    spec = make_spectrum(bumps=[(5732e6, 6e6, 10.0)])
    spec.floor_db = np.full(len(spec.freqs), -105.0)     # a floor above the bump hides it
    assert find_candidates(spec) == []


def test_estimate_floor_ignores_wide_signal():
    spec = make_spectrum(bumps=[(5750e6, 40e6, 20.0)])
    fl = estimate_floor(spec.freqs, spec.psd_db)
    assert np.all(np.abs(fl + 122.0) < 2.0)


def test_max_candidates_limit():
    bumps = [(5610e6 + 20e6 * i, 3e6, 15.0 + i) for i in range(12)]
    assert len(find_candidates(make_spectrum(bumps=bumps), max_candidates=5)) == 5


def test_frame_psd_scale_and_dc_notch():
    n, nfft = 64 * 1024, 1024
    k = np.arange(n)
    tone = 2047.0 * np.exp(2j * np.pi * (200 / nfft) * k)        # full-scale CW exactly on a bin
    p = frame_psd(tone.astype(np.complex64), nfft)
    assert p.shape == (64, nfft)
    assert abs(10 * np.log10(p.mean(axis=0).max())) < 0.1         # reads 0 dBFS
    dc = (300.0 + 0j) * np.ones(n, dtype=np.complex64)
    rng = np.random.default_rng(0)
    x = dc + (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64) * 20
    with_notch = frame_psd(x, nfft).mean(axis=0)
    without = frame_psd(x, nfft, dc_notch=0).mean(axis=0)
    c = nfft // 2
    assert without[c] > 100 * np.median(without)
    assert with_notch[c] < 3 * np.median(with_notch)


def test_low_trace_equals_mean_for_noise_and_drops_bursts():
    rng = np.random.default_rng(1)
    n, nfft = 256 * 1024, 1024
    x = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64) * 20
    p = frame_psd(x, nfft)
    ratio = np.median(low_trace(p) / p.mean(axis=0))
    assert 0.85 < ratio < 1.15
    x[: n // 10] *= 30                                            # a burst in 10 % of the frames
    p = frame_psd(x, nfft)
    assert np.median(p.mean(axis=0) / low_trace(p)) > 20
