"""Timing and level constants of the two composite video standards."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Standard:
    name: str
    line_rate: float          # Hz
    lines_per_frame: int      # 525 / 625 (also the nominal field length in half-lines)
    fsc: float                # colour subcarrier, Hz
    n_broad: int              # broad (vertical sync) pulses per field
    first_row_halflines: int  # half-lines from the first broad pulse to the line shown as row 0
    rows: int                 # picture rows (both fields)
    cols: int                 # picture columns for square pixels at 4:3
    active_start_us: float    # start of active video after the sync leading edge (0H)
    active_us: float          # active line length
    porch_us: tuple           # back porch after the sync pulse (coarse level estimate), after 0H
    clamp_us: tuple           # back-porch windows used for clamping the (burst-notched) luma, after 0H
    burst_us: tuple           # window inside the colour burst, after 0H
    white_over_sync: float    # (white - blank) / (blank - sync tip)
    setup: float              # pedestal some sources use: black level above blanking, fraction of (white - blank)
    luma_lp: tuple            # luma low-pass: (passband edge, stopband edge) Hz
    pal_switch: bool          # V axis alternates line by line

    @property
    def line_s(self) -> float:
        return 1.0 / self.line_rate


NTSC = Standard(
    name="NTSC", line_rate=15734.2657, lines_per_frame=525, fsc=3579545.45,
    n_broad=6, first_row_halflines=38, rows=480, cols=640,
    active_start_us=9.40, active_us=52.66, porch_us=(5.6, 8.8),
    clamp_us=((5.6, 7.9),), burst_us=(5.75, 7.35),
    white_over_sync=100.0 / 40.0, setup=0.075, luma_lp=(4.2e6, 5.3e6), pal_switch=False,
)

PAL = Standard(
    name="PAL", line_rate=15625.0, lines_per_frame=625, fsc=4433618.75,
    n_broad=5, first_row_halflines=44, rows=576, cols=768,
    active_start_us=10.50, active_us=52.0, porch_us=(6.0, 9.8),
    clamp_us=((5.9, 8.6),), burst_us=(6.05, 7.45),
    white_over_sync=700.0 / 300.0, setup=0.0, luma_lp=(5.0e6, 5.8e6), pal_switch=True,
)

STANDARDS = {"NTSC": NTSC, "PAL": PAL}


def get_standard(name: Optional[str]) -> Optional[Standard]:
    if name is None:
        return None
    try:
        return STANDARDS[name.upper()]
    except KeyError:
        raise ValueError(f"unknown video standard {name!r}; use 'NTSC' or 'PAL'") from None
