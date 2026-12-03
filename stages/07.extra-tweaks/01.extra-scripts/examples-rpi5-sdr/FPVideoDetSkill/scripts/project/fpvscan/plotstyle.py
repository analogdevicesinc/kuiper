"""Colour and mark tokens shared by the PNG report and the GUI.

Roles, not raw colours, are what the plotting code refers to. The categorical
slots are used in a fixed order and follow the signal class, never its rank:
slot 1 is the spectrum trace, slot 2 analog video, slot 3 digital video links.
"Other" signals are a neutral grey so they recede.
"""
from __future__ import annotations

from .types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER

THEMES = {
    "light": {
        "surface": "#ffffff",
        "plane": "#f9f9f9",
        "text": "#191919",
        "text2": "#666666",
        "grid": "#e7e7e7",
        "axis": "#c2c2c2",
        "trace": "#257de0",       # categorical slot 1
        "trace2": "#9c9c9c",      # max-hold, de-emphasised
        KIND_ANALOG: "#f47230",   # slot 2
        KIND_DIGITAL: "#00b894",  # slot 3
        KIND_OTHER: "#8a8a8a",
        "good": "#0aac23",
        "warning": "#fbb315",
        "critical": "#dc3c3d",
    },
    "dark": {
        "surface": "#191919",
        "plane": "#0b0b0b",
        "text": "#efefef",
        "text2": "#9c9c9c",
        "grid": "#303030",
        "axis": "#474747",
        "trace": "#338ced",
        "trace2": "#6f6f6f",
        KIND_ANALOG: "#e76624",
        KIND_DIGITAL: "#00a888",
        KIND_OTHER: "#8a8a8a",
        "good": "#0aac23",
        "warning": "#fbb315",
        "critical": "#dc3c3d",
    },
}

KIND_NAMES = {
    KIND_ANALOG: "Analog video",
    KIND_DIGITAL: "Digital link (probable)",
    KIND_OTHER: "Other",
}

LINE_WIDTH = 2
BAND_ALPHA = 0.14      # opacity of the occupied-bandwidth wash under a detection


def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
