"""FPV video channel tables and default scan ranges."""
from __future__ import annotations

from typing import Optional, Tuple

# 5.8 GHz analog FPV bands, channel centres in MHz (channels 1..8).
BANDS_5G8 = {
    "A": (5865, 5845, 5825, 5805, 5785, 5765, 5745, 5725),
    "B": (5733, 5752, 5771, 5790, 5809, 5828, 5847, 5866),
    "E": (5705, 5685, 5665, 5645, 5885, 5905, 5925, 5945),
    "F": (5740, 5760, 5780, 5800, 5820, 5840, 5860, 5880),
    "R": (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917),
    "L": (5362, 5399, 5436, 5473, 5510, 5547, 5584, 5621),
}

# Common analog video channels in the older bands, MHz. Vendors differ, so
# these are labels of convenience rather than a standard.
CHANNELS_1G2 = (1080, 1120, 1160, 1200, 1240, 1258, 1280, 1320, 1360)
CHANNELS_2G4 = (2370, 2390, 2410, 2414, 2430, 2432, 2450, 2468, 2470, 2490, 2510)

# name -> centre frequency in Hz
CHANNELS = {}
for _band, _freqs in BANDS_5G8.items():
    for _i, _f in enumerate(_freqs, start=1):
        CHANNELS[f"{_band}{_i}"] = _f * 1e6
for _f in CHANNELS_1G2:
    CHANNELS[f"1G2-{_f}"] = _f * 1e6
for _f in CHANNELS_2G4:
    CHANNELS[f"2G4-{_f}"] = _f * 1e6

# Default sweep ranges in Hz, in priority order.
SCAN_RANGES = {
    "5.8G": (5325e6, 5975e6),
    "2.4G": (2360e6, 2520e6),
    "1.2G": (1040e6, 1400e6),
}

# Preference when two channel names share (nearly) the same frequency.
_BAND_PRIORITY = "RFABEL"


def nearest_channel(fc: float, max_offset: float = 6e6) -> Tuple[Optional[str], Optional[float]]:
    """Return (name, nominal_fc) of the FPV channel closest to `fc`, or
    (None, None) if nothing lies within `max_offset` Hz. Channels that coincide
    (R7 and F8 are both 5880 MHz) are resolved in favour of the more common band."""
    cands = [(abs(f - fc), name, f) for name, f in CHANNELS.items() if abs(f - fc) <= max_offset]
    if not cands:
        return None, None
    d_min = min(c[0] for c in cands)
    tied = [c for c in cands if c[0] - d_min <= 0.1e6]

    def prio(c):
        return (_BAND_PRIORITY.find(c[1][0]) if c[1][0] in _BAND_PRIORITY else 99, c[0])

    _, name, f = min(tied, key=prio)
    return name, f
