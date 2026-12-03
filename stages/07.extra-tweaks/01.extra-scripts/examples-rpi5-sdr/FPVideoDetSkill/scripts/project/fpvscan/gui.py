"""Desktop front end (PyQt6 + pyqtgraph).

One window shows the sweep spectrum, the list of detections and the live
picture of the selected feed. The Pluto has a single receive chain, so the
receiver is always doing exactly one thing: connecting, scanning, viewing or
idling. All radio work happens on `RadioWorker`'s thread; the window only
reacts to its signals.
"""
from __future__ import annotations

import os
import queue
import re
import sys
import tempfile
import threading
import time
from typing import List, Optional, Sequence, Tuple

import numpy as np
import pyqtgraph as pg
from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt, pyqtSignal

from .channels import SCAN_RANGES
from .plotstyle import BAND_ALPHA, KIND_NAMES, LINE_WIDTH, THEMES
from .session import Session, parse_ranges
from .types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER, Detection, Frame

MODES = ("quality", "balanced", "fast")
MODE_HINTS = {
    "quality": "Full interlaced frame at 20 MSPS: best picture, about 10 pictures/s",
    "balanced": "Full frame at 14 MSPS: slightly softer, about 16 pictures/s",
    "fast": "Single field at 20 MSPS: half the vertical resolution, about 20 pictures/s",
}
MATCH_HZ = 2e6              # a feed within this distance after a rescan is the same feed
STALE_S = 1.5               # no picture for this long while viewing => say so

ST_CONNECTING, ST_SCANNING, ST_VIEWING, ST_IDLE, ST_ERROR = "connecting", "scanning", "viewing", "idle", "error"


# --------------------------------------------------------------------------- #
# radio side
# --------------------------------------------------------------------------- #
class _Abort(Exception):
    """Raised inside the scanner's progress callback to abandon a sweep."""


class GuiSession(Session):
    """`Session` plus the two things the window needs on top of it."""

    def scan(self, progress=None, on_detection=None):
        from .scan import scan
        t0 = time.perf_counter()
        self.result = scan(self.radio, ranges=self.ranges, progress=progress, on_detection=on_detection)
        self.scan_seconds = time.perf_counter() - t0
        return self.result

    def set_colour(self, on: bool) -> None:
        self.colour = bool(on)
        if self._decoder is not None:
            self._decoder.colour = bool(on)


def make_radio(args):
    """Radio source for the window. Simulation and replay run in real time so a
    person sees realistic motion and frame rates."""
    from .session import open_radio
    radio, desc = open_radio(uri=getattr(args, "uri", None), sim=bool(getattr(args, "sim", False)),
                             replay=getattr(args, "replay", None), verbose=bool(getattr(args, "verbose", False)),
                             realtime=bool(getattr(args, "realtime", True)))
    return radio, desc[:1].upper() + desc[1:]


def same_feed(a: Optional[Detection], b: Optional[Detection]) -> bool:
    return a is not None and b is not None and a.kind == b.kind and abs(a.fc - b.fc) <= MATCH_HZ


def friendly_error(exc: BaseException, where: str, args) -> str:
    text = str(exc).strip() or type(exc).__name__
    if where == "open":
        if getattr(args, "sim", False) or getattr(args, "replay", None):
            return f"Could not start the signal source.\n{text}"
        from . import DEFAULT_URI
        uri = getattr(args, "uri", None) or DEFAULT_URI
        return (f"Could not open the radio at {uri}.\n{text}\n"
                "Check that the Pluto is plugged in and powered, then retry.")
    if where == "scan":
        return f"The radio stopped responding during the scan.\n{text}\nCheck the connection, then retry."
    return f"The radio stopped responding.\n{text}\nCheck the connection, then retry."


class RadioWorker(QtCore.QObject):
    """Owns the Session. Commands arrive through `post()`; results leave as signals.

    The radio work runs on a daemon thread rather than a QThread: a libiio call
    can block for many seconds on a dead network address, and a daemon thread
    lets the window close at once without killing a thread in the middle of it.
    """
    stateChanged = pyqtSignal(str)                 # one of the ST_* states
    opened = pyqtSignal(str)                       # description of the source
    scanProgress = pyqtSignal(str, float, object)  # stage, fraction, spectrum so far
    detectionFound = pyqtSignal(object)            # Detection confirmed during a scan
    scanFinished = pyqtSignal(object, object)      # ScanResult, Detection now selected (or None)
    frameReady = pyqtSignal(object, object)        # Frame, the Detection it was decoded from
    viewTick = pyqtSignal(dict)                    # viewer statistics after every burst
    failed = pyqtSignal(str)                       # readable error message

    def __init__(self, args, ranges: Sequence[Tuple[float, float]], mode: str = "quality",
                 colour: bool = True, parent=None):
        super().__init__(parent)
        self.args = args
        self._ranges = list(ranges)
        self._mode = mode if mode in MODES else "quality"
        self._colour = bool(colour)
        self._auto_s = 0.0
        self._q: "queue.Queue" = queue.Queue()
        self._stop = False
        self._session: Optional[GuiSession] = None
        self._other: Optional[Detection] = None     # non-video detection the user is looking at
        self._last_scan = 0.0
        self._thread: Optional[threading.Thread] = None

    # -- called from the UI thread ------------------------------------------- #
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self.run, name="fpvscan-radio", daemon=True)
            self._thread.start()

    def post(self, cmd: str, *a) -> None:
        self._q.put((cmd, a))

    def stop(self) -> None:
        self._stop = True
        self._q.put(("stop", ()))

    def wait(self, msecs: int = 5000) -> bool:
        """True once the worker has finished (and closed the radio)."""
        if self._thread is None:
            return True
        self._thread.join(msecs / 1000.0)
        return not self._thread.is_alive()

    # -- worker thread --------------------------------------------------------- #
    def run(self) -> None:
        want_open = want_scan = True
        where = "open"
        try:
            while not self._stop:
                ses = self._session
                busy = (ses is None and want_open) or (ses is not None and (want_scan or ses.selected is not None))
                try:
                    cmd, a = self._q.get_nowait() if busy else self._q.get(timeout=0.1)
                except queue.Empty:
                    cmd, a = None, ()
                if cmd == "stop":
                    break
                if cmd == "open":
                    want_open = want_scan = True
                elif cmd == "scan":
                    want_scan = True
                elif cmd == "ranges":
                    self._ranges = list(a[0])
                    if ses is not None:
                        ses.ranges = list(a[0])
                elif cmd == "auto":
                    self._auto_s = float(a[0])
                elif cmd == "mode":
                    self._mode = a[0]
                elif cmd == "colour":
                    self._colour = bool(a[0])
                try:
                    if cmd == "select" and ses is not None:
                        where = "view"
                        self._select(a[0])
                    elif cmd == "mode" and ses is not None:
                        where = "view"
                        ses.set_mode(self._mode)
                    elif cmd == "colour" and ses is not None:
                        ses.set_colour(self._colour)
                    if cmd is not None:
                        continue                      # drain commands before touching the radio
                    if ses is None:
                        if want_open:
                            want_open = False
                            where = "open"
                            self.stateChanged.emit(ST_CONNECTING)
                            self._open()
                        continue
                    if want_scan or self._auto_due():
                        want_scan = False
                        where = "scan"
                        self._scan()
                        continue
                    if ses.selected is not None:
                        where = "view"
                        feed = ses.selected
                        for fr in ses.view_step():
                            self.frameReady.emit(fr, feed)
                        st = ses.stats
                        self.viewTick.emit({"fps": st.fps, "buffers": st.buffers, "frames": st.frames,
                                            "locked_frames": st.locked_frames, "capture_ms": st.capture_ms,
                                            "decode_ms": st.decode_ms})
                except _Abort:
                    break
                except Exception as exc:                # radio trouble: report, drop the device, wait for Retry
                    if self._stop:
                        break
                    self._close_session()
                    want_open = want_scan = False
                    self.failed.emit(friendly_error(exc, where, self.args))
                    self.stateChanged.emit(ST_ERROR)
        finally:
            self._close_session()

    def _close_session(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None

    def _open(self) -> None:
        radio, desc = make_radio(self.args)
        self._session = GuiSession(radio, self._ranges, mode=self._mode, colour=self._colour)
        self._other = None
        self.opened.emit(desc)

    def _auto_due(self) -> bool:
        return self._auto_s > 0 and (time.monotonic() - self._last_scan) >= self._auto_s

    def _select(self, det: Optional[Detection]) -> None:
        ses = self._session
        if det is not None and det.kind == KIND_ANALOG:
            self._other = None
            ses.select(det)
            self.stateChanged.emit(ST_VIEWING)
        else:
            self._other = det
            ses.select(None)
            self.stateChanged.emit(ST_IDLE)

    def _scan(self) -> None:
        ses = self._session
        was_viewing, was_other = ses.selected, self._other
        self.stateChanged.emit(ST_SCANNING)

        def progress(stage, fraction, spectrum=None):
            if self._stop:
                raise _Abort()
            self.scanProgress.emit(str(stage), float(fraction), spectrum)

        res = ses.scan(progress, on_detection=self.detectionFound.emit)
        self._last_scan = time.monotonic()
        dets = list(res.detections)
        target = next((d for d in dets if same_feed(d, was_viewing)), None)
        if target is None and was_other is not None:
            target = next((d for d in dets if same_feed(d, was_other)), None)
        if target is None:
            target = ses.strongest_analog()
        self.scanFinished.emit(res, target)
        self._select(target)


# --------------------------------------------------------------------------- #
# widgets
# --------------------------------------------------------------------------- #
def _qcolor(hex_colour: str, alpha: float = 1.0) -> QtGui.QColor:
    c = QtGui.QColor(hex_colour)
    c.setAlphaF(alpha)
    return c


def _dot(colour: str) -> str:
    return f'<span style="color:{colour}">&#9679;</span>'


def describe(det: Detection) -> str:
    """'R3 · 5732 MHz · NTSC' for a feed, '5800 MHz' for anything else."""
    parts = []
    if det.channel:
        parts.append(det.channel)
    parts.append(f"{det.fc / 1e6:.0f} MHz")
    if det.kind == KIND_ANALOG and det.standard:
        parts.append(det.standard)
    return " · ".join(parts)


def short_label(det: Detection) -> str:
    """Class label without its parenthetical detail (the table has columns for that)."""
    text = det.label or KIND_NAMES.get(det.kind, det.kind)
    return re.sub(r"\s*\([^()]*\)\s*$", "", text) or text


def explain_no_picture(det: Detection) -> str:
    where = f"{det.fc / 1e6:.0f} MHz"
    if det.kind == KIND_DIGITAL:
        return (f"Probable digital video link at {where}.\n"
                "Detected, but not decoded: digital links are proprietary and mostly encrypted.")
    label = det.label or "This signal"
    return f"{label} at {where}.\nNot a video signal, so there is no picture."


class VideoView(QtWidgets.QWidget):
    """The picture, letterboxed to its aspect ratio, with an optional message."""

    def __init__(self, theme: dict, parent=None):
        super().__init__(parent)
        self._th = theme
        self._image: Optional[QtGui.QImage] = None
        self._array = None
        self._message = ""
        self._dim = False
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)

    def set_frame(self, image: Optional[np.ndarray]) -> None:
        if image is None:
            self._image = self._array = None
        else:
            arr = np.ascontiguousarray(image[..., :3], dtype=np.uint8)
            h, w = arr.shape[:2]
            self._array = arr          # QImage does not copy: keep the buffer alive
            self._image = QtGui.QImage(arr.data, w, h, 3 * w, QtGui.QImage.Format.Format_RGB888)
        self.update()

    def set_message(self, text: str = "", dim: bool = False) -> None:
        if text != self._message or dim != self._dim:
            self._message, self._dim = text, dim
            self.update()

    def has_picture(self) -> bool:
        return self._image is not None

    def message(self) -> str:
        return self._message

    def picture_rect(self) -> QtCore.QRect:
        """Largest 4:3 rectangle (or the picture's own ratio) centred in the widget."""
        w, h = self.width(), self.height()
        ar = (self._image.width() / self._image.height()) if self._image is not None else 4 / 3
        pw, ph = (w, int(round(w / ar))) if w / max(h, 1) < ar else (int(round(h * ar)), h)
        return QtCore.QRect((w - pw) // 2, (h - ph) // 2, pw, ph)

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor("#000000"))
        rect = self.picture_rect()
        if self._image is not None:
            p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
            if self._dim:
                p.setOpacity(0.28)
            p.drawImage(rect, self._image)
            p.setOpacity(1.0)
        if self._message:
            font = self.font()
            font.setPointSizeF(font.pointSizeF() + 2)
            p.setFont(font)
            p.setPen(QtGui.QColor(self._th["text"]))
            box = self.rect().adjusted(32, 24, -32, -24)
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self._message)
        p.end()


class _Panel:
    """One band of the sweep."""

    def __init__(self, plot: pg.PlotItem, f_lo: float, f_hi: float, theme: dict):
        self.plot, self.f_lo, self.f_hi = plot, f_lo, f_hi
        self.max_curve = plot.plot(pen=pg.mkPen(theme["trace2"], width=1))
        self.max_curve.setZValue(1)
        self.mean_curve = plot.plot(pen=pg.mkPen(theme["trace"], width=LINE_WIDTH))
        self.mean_curve.setZValue(2)
        self.cross = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(theme["text2"], width=1))
        self.cross.setZValue(10)
        self.cross.hide()
        plot.addItem(self.cross, ignoreBounds=True)
        self.items: list = []          # washes and labels of the current detections
        self.labels: list = []         # (TextItem, Detection) for the labelled ones
        self.x = np.zeros(0)
        self.y = np.zeros(0)
        self.top = np.zeros(0)


class SpectrumView(QtWidgets.QWidget):
    """Sweep spectrum, one panel per scanned band on a shared power axis."""
    detectionClicked = pyqtSignal(object)

    def __init__(self, theme: dict, parent=None):
        super().__init__(parent)
        self._th = theme
        self._panels: List[_Panel] = []
        self._dets: List[Detection] = []
        self._selected: Optional[Detection] = None
        self._ylim: Optional[Tuple[float, float]] = None
        self._data_lo: Optional[float] = None       # bottom of the power axis
        self._data_top: Optional[float] = None      # highest trace value
        self._label_rows = 0
        self._in_layout = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 6)
        lay.setSpacing(2)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(18)
        title = QtWidgets.QLabel("Sweep spectrum")
        title.setObjectName("panelTitle")
        head.addWidget(title)
        th = theme
        legend = (f'<span style="color:{th["trace"]}">&#9473;&#9473;</span>&nbsp;Mean power'
                  f'&nbsp;&nbsp;&nbsp;&nbsp;<span style="color:{th["trace2"]}">&#9472;&#9472;</span>&nbsp;Max hold'
                  + "".join(f'&nbsp;&nbsp;&nbsp;&nbsp;<span style="color:{th[k]}">&#9632;</span>&nbsp;{KIND_NAMES[k]}'
                            for k in (KIND_ANALOG, KIND_DIGITAL, KIND_OTHER)))
        self.legend = QtWidgets.QLabel(legend)
        self.legend.setObjectName("secondary")
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        head.addWidget(self.legend)
        head.addStretch(1)
        self.readout = QtWidgets.QLabel("")
        self.readout.setObjectName("secondary")
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.readout.setMinimumWidth(330)
        head.addWidget(self.readout)
        lay.addLayout(head)

        self.glw = pg.GraphicsLayoutWidget()
        self.glw.setBackground(theme["surface"])
        self.glw.ci.layout.setContentsMargins(0, 2, 0, 0)
        self.glw.ci.layout.setHorizontalSpacing(14)
        lay.addWidget(self.glw, 1)
        self._move_proxy = pg.SignalProxy(self.glw.scene().sigMouseMoved, rateLimit=60, slot=self._on_move)
        self.glw.scene().sigMouseClicked.connect(self._on_click)

    # -- structure ------------------------------------------------------------ #
    def set_ranges(self, ranges: Sequence[Tuple[float, float]]) -> None:
        """(Re)build the panels: one per range, ascending in frequency."""
        ranges = sorted({(float(lo), float(hi)) for lo, hi in ranges})
        if [(p.f_lo, p.f_hi) for p in self._panels] == ranges:
            return
        th = self._th
        self.glw.clear()
        self._panels = []
        self._ylim = None
        self._data_lo = self._data_top = None
        self._label_rows = 0
        spans = np.array([hi - lo for lo, hi in ranges], dtype=float)
        weights = np.maximum(spans / spans.sum(), 0.16) if len(spans) else spans
        first = None
        for i, (lo, hi) in enumerate(ranges):
            plot = self.glw.addPlot(row=0, col=i)
            plot.setMenuEnabled(False)
            plot.hideButtons()
            plot.setMouseEnabled(x=True, y=False)
            plot.setClipToView(True)
            plot.setDownsampling(auto=True, mode="peak")
            plot.showGrid(x=True, y=True, alpha=0.35)
            for name in ("left", "bottom"):
                ax = plot.getAxis(name)
                ax.setPen(pg.mkPen(th["axis"], width=1))
                ax.setTextPen(pg.mkPen(th["text2"]))
                ax.setStyle(tickLength=0)
            vb = plot.getViewBox()
            vb.setLimits(xMin=lo / 1e6, xMax=hi / 1e6, minXRange=5.0)
            plot.setXRange(lo / 1e6, hi / 1e6, padding=0)
            plot.setYRange(-120.0, -40.0, padding=0)
            if first is None:
                first = plot
                plot.getAxis("left").setWidth(44)
                plot.setLabel("left", "dB", **{"color": th["text2"], "font-size": "9pt"})
            else:
                plot.setYLink(first)
                plot.getAxis("left").setStyle(showValues=False)
                plot.getAxis("left").setWidth(6)
            self.glw.ci.layout.setColumnStretchFactor(i, int(1000 * weights[i]))
            self._panels.append(_Panel(plot, lo, hi, th))
            vb.sigResized.connect(self._layout)
            vb.sigXRangeChanged.connect(self._layout)
        if self._panels:
            self.glw.addLabel("Frequency (MHz)", row=1, col=0, colspan=len(self._panels),
                              color=th["text2"], size="9pt")
        self._dets = []
        self._selected = None

    def begin_sweep(self) -> None:
        """A new sweep is starting: its traces replace the old ones hop by hop,
        and the power axis is fitted to the new data."""
        self._data_lo = self._data_top = None

    # -- data ------------------------------------------------------------------ #
    def set_spectrum(self, spectrum) -> None:
        if spectrum is None or not self._panels:
            return
        f = np.asarray(spectrum.freqs, dtype=float)
        y = np.asarray(spectrum.psd_db, dtype=float)
        ymax = None if getattr(spectrum, "psd_max_db", None) is None else np.asarray(spectrum.psd_max_db, dtype=float)
        if len(f) == 0:
            return
        ok = np.isfinite(y)
        if ok.any():
            top = ymax[np.isfinite(ymax)].max() if ymax is not None and np.isfinite(ymax).any() else y[ok].max()
            lo = float(np.floor((np.percentile(y[ok], 1) - 4) / 10) * 10)
            top = float(max(top, y[ok].max()))
            # Within one sweep the axis only ever grows, so it does not jump about.
            self._data_lo = lo if self._data_lo is None else min(lo, self._data_lo)
            self._data_top = top if self._data_top is None else max(top, self._data_top)
        for p in self._panels:
            sel = (f >= p.f_lo - 1) & (f <= p.f_hi + 1)
            p.x, p.y = f[sel] / 1e6, y[sel]
            p.top = ymax[sel] if ymax is not None else p.y
            p.mean_curve.setData(p.x, p.y)
            if ymax is not None:
                p.max_curve.setData(p.x, p.top)
            else:
                p.max_curve.setData([], [])
        self._layout()

    def set_detections(self, dets: Sequence[Detection], selected: Optional[Detection]) -> None:
        self._dets = list(dets)
        self._selected = selected
        th = self._th
        for p in self._panels:
            for it in p.items:
                p.plot.removeItem(it)
            p.items = []
            p.labels = []
            for d in self._dets:
                if not (p.f_lo <= d.fc <= p.f_hi):
                    continue
                is_sel = d is selected
                half = max(d.bw, 1.5e6) / 2
                x0, x1 = (d.fc - half) / 1e6, (d.fc + half) / 1e6
                colour = th[d.kind]
                edge = pg.mkPen(_qcolor(colour, 0.9), width=1) if is_sel else pg.mkPen(None)
                wash = pg.LinearRegionItem(values=(x0, x1), movable=False,
                                           brush=_qcolor(colour, 0.36 if is_sel else BAND_ALPHA + 0.04), pen=edge)
                wash.setZValue(-10)
                p.plot.addItem(wash, ignoreBounds=True)
                p.items.append(wash)
                if d.kind == KIND_ANALOG or is_sel:
                    text = describe(d) if d.kind == KIND_ANALOG else f"{d.fc / 1e6:.0f} MHz"
                    label = pg.TextItem(html=f'{_dot(colour)}&nbsp;<span style="color:{th["text"]}">{text}</span>',
                                        anchor=(0.5, 0.0))
                    label.setZValue(6)
                    p.plot.addItem(label, ignoreBounds=True)
                    p.items.append(label)
                    p.labels.append((label, d))
        self._layout()

    def _layout(self, *_a) -> None:
        """Place the labels in rows along the top of each panel (a label that
        would collide with its neighbour drops to the next row), and give the
        power axis enough headroom that they clear the traces."""
        if self._in_layout or not self._panels:
            return
        self._in_layout = True
        try:
            placements = []
            rows_max = 0
            for p in self._panels:
                vb = p.plot.getViewBox()
                width = max(float(vb.width()), 1.0)
                x0, x1 = vb.viewRange()[0]
                px_per_mhz = width / max(x1 - x0, 1e-9)
                rows: List[List[Tuple[float, float]]] = []
                for label, d in sorted(p.labels, key=lambda t: t[1].fc):
                    w = float(label.boundingRect().width())
                    cx = (d.fc / 1e6 - x0) * px_per_mhz
                    ax, left = 0.5, cx - w / 2
                    if left < 2:
                        ax, left = 0.0, cx
                    elif left + w > width - 2:
                        ax, left = 1.0, cx - w
                    k = 0
                    while k < len(rows) and any(left < r + 8 and left + w > l - 8 for l, r in rows[k]):
                        k += 1
                    if k == len(rows):
                        rows.append([])
                    rows[k].append((left, left + w))
                    placements.append((label, d, ax, k))
                rows_max = max(rows_max, len(rows))
            self._label_rows = rows_max
            hi = self._apply_yrange()
            for label, d, ax, k in placements:
                label.setAnchor((ax, -0.15 - 1.1 * k))
                label.setPos(d.fc / 1e6, hi)
        finally:
            self._in_layout = False

    def _apply_yrange(self) -> float:
        if self._data_lo is None or self._data_top is None:
            return self._panels[0].plot.getViewBox().viewRange()[1][1]
        lo, top = self._data_lo, self._data_top + 3.0
        height = max(float(self._panels[0].plot.getViewBox().height()), 40.0)
        need_px = 8.0 + 19.0 * self._label_rows
        r = min(need_px / height, 0.55)
        hi = float(np.ceil(((top - lo * r) / (1.0 - r)) / 5.0) * 5.0)
        hi = max(hi, lo + 20.0)
        self._ylim = (lo, hi)
        self._panels[0].plot.setYRange(lo, hi, padding=0)
        return hi

    # -- mouse ----------------------------------------------------------------- #
    def _locate(self, scene_pos):
        for p in self._panels:
            vb = p.plot.getViewBox()
            if vb.sceneBoundingRect().contains(scene_pos):
                return p, vb.mapSceneToView(scene_pos)
        return None, None

    def detection_at(self, f_hz: float, slack_hz: float = 0.0) -> Optional[Detection]:
        hits = [d for d in self._dets if abs(f_hz - d.fc) <= max(d.bw, 1.5e6) / 2 + slack_hz]
        return min(hits, key=lambda d: abs(f_hz - d.fc)) if hits else None

    def _on_move(self, evt) -> None:
        panel, pt = self._locate(evt[0])
        for p in self._panels:
            p.cross.setVisible(p is panel)
        if panel is None:
            self.readout.setText("")
            return
        x = float(pt.x())
        panel.cross.setPos(x)
        text = f"{x:.2f} MHz"
        if len(panel.x):
            i = int(np.clip(np.searchsorted(panel.x, x), 0, len(panel.x) - 1))
            text += f"&nbsp;&nbsp;{panel.y[i]:.1f} dB"
        det = self.detection_at(x * 1e6)
        if det is not None:
            name = (det.channel + " · ") if det.channel else ""
            text = (f'{_dot(self._th[det.kind])}&nbsp;{name}{KIND_NAMES.get(det.kind, det.kind)}'
                    f'&nbsp;&nbsp;&nbsp;{text}')
        self.readout.setText(text)

    def _on_click(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        panel, pt = self._locate(event.scenePos())
        if panel is None:
            return
        if event.double():                         # back to the whole band after zooming
            panel.plot.setXRange(panel.f_lo / 1e6, panel.f_hi / 1e6, padding=0)
            return
        px_hz = panel.plot.getViewBox().viewPixelSize()[0] * 1e6
        det = self.detection_at(float(pt.x()) * 1e6, slack_hz=6 * px_hz)
        if det is not None:
            self.detectionClicked.emit(det)


class DetectionTable(QtWidgets.QTableWidget):
    """The list of detections; selecting a row selects that signal."""
    detectionSelected = pyqtSignal(object)
    HEADERS = ("", "Chan", "MHz", "Class", "Std", "BW MHz", "SNR dB", "Duty", "Conf")
    COL_CLASS = 3

    def __init__(self, theme: dict, parent=None):
        super().__init__(0, len(self.HEADERS), parent)
        self._th = theme
        self._dets: List[Detection] = []
        self._quiet = False
        self._icons = {k: self._make_icon(theme[k]) for k in (KIND_ANALOG, KIND_DIGITAL, KIND_OTHER)}
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(26)
        hh = self.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setMinimumSectionSize(20)
        for c in range(len(self.HEADERS)):
            hh.setSectionResizeMode(c, QtWidgets.QHeaderView.ResizeMode.Stretch if c == self.COL_CLASS
                                    else QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
            item = self.horizontalHeaderItem(c)
            item.setTextAlignment(int((Qt.AlignmentFlag.AlignLeft if c in (1, 3, 4) else Qt.AlignmentFlag.AlignRight)
                                      | Qt.AlignmentFlag.AlignVCenter))
        self.itemSelectionChanged.connect(self._on_selection)

    @staticmethod
    def _make_icon(colour: str) -> QtGui.QIcon:
        pm = QtGui.QPixmap(14, 14)
        pm.fill(Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(colour))
        p.drawEllipse(2, 2, 10, 10)
        p.end()
        return QtGui.QIcon(pm)

    def detections(self) -> List[Detection]:
        return list(self._dets)

    def set_detections(self, dets: Sequence[Detection], selected: Optional[Detection] = None) -> None:
        self._quiet = True
        try:
            self._dets = list(dets)
            self.setRowCount(len(self._dets))
            for r, d in enumerate(self._dets):
                cells = ("", d.channel or "–", f"{d.fc / 1e6:.1f}", short_label(d),
                         d.standard or "–", f"{d.bw / 1e6:.1f}", f"{d.snr_db:.0f}",
                         f"{100 * d.duty_cycle:.0f}%", f"{d.confidence:.2f}")
                for c, text in enumerate(cells):
                    item = QtWidgets.QTableWidgetItem(text)
                    if c == 0:
                        item.setIcon(self._icons.get(d.kind, self._icons[KIND_OTHER]))
                        item.setToolTip(KIND_NAMES.get(d.kind, d.kind))
                    elif c == self.COL_CLASS:
                        item.setToolTip(d.label or text)
                    item.setTextAlignment(int((Qt.AlignmentFlag.AlignLeft if c in (1, 3, 4)
                                               else Qt.AlignmentFlag.AlignRight) | Qt.AlignmentFlag.AlignVCenter))
                    self.setItem(r, c, item)
            self._apply_selection(selected)
        finally:
            self._quiet = False

    def select(self, det: Optional[Detection]) -> None:
        self._quiet = True
        try:
            self._apply_selection(det)
        finally:
            self._quiet = False

    def _apply_selection(self, det: Optional[Detection]) -> None:
        self.clearSelection()
        for r, d in enumerate(self._dets):
            if d is det:
                self.selectRow(r)
                break

    def _on_selection(self) -> None:
        if self._quiet:
            return
        rows = self.selectionModel().selectedRows()
        if rows:
            self.detectionSelected.emit(self._dets[rows[0].row()])


# --------------------------------------------------------------------------- #
# main window
# --------------------------------------------------------------------------- #
def _band_title(lo: float, hi: float) -> str:
    for name, rng in SCAN_RANGES.items():
        if abs(rng[0] - lo) < 1 and abs(rng[1] - hi) < 1:
            return name.replace("G", " GHz")
    return f"{lo / 1e6:.0f}–{hi / 1e6:.0f} MHz"


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, args, theme: str = "dark"):
        super().__init__()
        self.args = args
        self.th = THEMES[theme]
        self.state = ST_CONNECTING
        self.selected: Optional[Detection] = None
        self.frame: Optional[Frame] = None
        self.error_text = ""
        self._last_frame_t = 0.0
        self._view_since = 0.0
        self._stats: dict = {}
        self._scan_stage, self._scan_fraction = "", 0.0
        self._fresh_list = False          # the table already shows this scan's detections
        self._scan_info = ""
        self._source = ""
        self._save_dir = os.getcwd()

        chosen = parse_ranges(getattr(args, "band", None), getattr(args, "ranges", None))
        self._band_boxes: List[Tuple[QtWidgets.QCheckBox, Tuple[float, float]]] = []

        self.setWindowTitle("FPV video scanner")
        self.resize(1500, 920)
        self.setMinimumSize(1040, 640)
        self._build(chosen)
        self._apply_style()

        self.set_mode(getattr(args, "mode", "quality"))
        self.worker = RadioWorker(args, self._ranges(), mode=self.mode(), colour=True)
        w = self.worker
        w.stateChanged.connect(self._on_state)
        w.opened.connect(self._on_opened)
        w.scanProgress.connect(self._on_progress)
        w.detectionFound.connect(self._on_detection)
        w.scanFinished.connect(self._on_scan_finished)
        w.frameReady.connect(self._on_frame)
        w.viewTick.connect(self._on_tick)
        w.failed.connect(self._on_failed)

        self._watch = QtCore.QTimer(self)
        self._watch.setInterval(400)
        self._watch.timeout.connect(self._refresh)
        self._watch.start()

        self.spectrum.set_ranges(self._ranges())
        self._refresh()
        w.start()

    # -- construction ----------------------------------------------------------- #
    def _build(self, chosen: Sequence[Tuple[float, float]]) -> None:
        th = self.th
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 6)
        root.setSpacing(8)

        # top bar: what the receiver is doing, and the scan controls
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(10)
        self.state_label = QtWidgets.QLabel()
        self.state_label.setObjectName("state")
        self.state_label.setTextFormat(Qt.TextFormat.RichText)
        self.state_label.setMinimumWidth(300)
        bar.addWidget(self.state_label)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(170, 6)
        self.progress.setRange(0, 1000)
        bar.addWidget(self.progress)
        bar.addStretch(1)
        lab = QtWidgets.QLabel("Bands")
        lab.setObjectName("secondary")
        bar.addWidget(lab)
        named = list(SCAN_RANGES.values())
        entries = [(rng, rng in [tuple(c) for c in chosen]) for rng in named]
        entries += [(tuple(c), True) for c in chosen if tuple(c) not in named]
        for rng, on in entries:
            box = QtWidgets.QCheckBox(_band_title(*rng))
            box.setChecked(on)
            box.setToolTip(f"{rng[0] / 1e6:.0f}–{rng[1] / 1e6:.0f} MHz. Applies to the next scan.")
            box.toggled.connect(self._on_bands)
            bar.addWidget(box)
            self._band_boxes.append((box, rng))
        bar.addSpacing(8)
        self.auto_box = QtWidgets.QCheckBox("Auto rescan every")
        self.auto_box.setToolTip("Sweep again at this interval. The picture pauses during a rescan.")
        self.auto_box.toggled.connect(self._on_auto)
        bar.addWidget(self.auto_box)
        self.auto_spin = QtWidgets.QSpinBox()
        self.auto_spin.setRange(5, 3600)
        self.auto_spin.setValue(30)
        self.auto_spin.setSuffix(" s")
        self.auto_spin.valueChanged.connect(self._on_auto)
        bar.addWidget(self.auto_spin)
        self.rescan_btn = QtWidgets.QPushButton("Rescan")
        self.rescan_btn.setShortcut(QtGui.QKeySequence("Ctrl+R"))
        self.rescan_btn.setToolTip("Sweep the selected bands now (Ctrl+R)")
        self.rescan_btn.clicked.connect(self.rescan)
        bar.addWidget(self.rescan_btn)
        root.addLayout(bar)

        # video (largest) | detections
        video_card = QtWidgets.QFrame()
        video_card.setObjectName("card")
        vlay = QtWidgets.QVBoxLayout(video_card)
        vlay.setContentsMargins(0, 0, 0, 0)
        vlay.setSpacing(0)
        self.video = VideoView(th)
        vlay.addWidget(self.video, 1)
        self.retry_btn = QtWidgets.QPushButton("Retry", self.video)
        self.retry_btn.setObjectName("primary")
        self.retry_btn.clicked.connect(self.retry)
        self.retry_btn.hide()
        strip = QtWidgets.QHBoxLayout()
        strip.setContentsMargins(10, 6, 10, 6)
        strip.setSpacing(10)
        self.video_status = QtWidgets.QLabel()
        self.video_status.setObjectName("secondary")
        self.video_status.setTextFormat(Qt.TextFormat.RichText)
        self.video_status.setMinimumWidth(335)
        self.video_status.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        strip.addWidget(self.video_status, 1)
        self.mode_box = QtWidgets.QComboBox()
        self.mode_box.setAccessibleName("Viewer mode")
        for m in MODES:
            self.mode_box.addItem(m.capitalize(), m)
            self.mode_box.setItemData(self.mode_box.count() - 1, MODE_HINTS[m], Qt.ItemDataRole.ToolTipRole)
        self.mode_box.currentIndexChanged.connect(self._on_mode)
        strip.addWidget(self.mode_box)
        self.colour_box = QtWidgets.QCheckBox("Colour")
        self.colour_box.setChecked(True)
        self.colour_box.setToolTip("Decode colour. Untick for a monochrome picture.")
        self.colour_box.toggled.connect(lambda on: self.worker.post("colour", on))
        strip.addWidget(self.colour_box)
        self.save_btn = QtWidgets.QPushButton("Save picture…")
        self.save_btn.setShortcut(QtGui.QKeySequence("Ctrl+S"))
        self.save_btn.setToolTip("Save the current picture as PNG (Ctrl+S)")
        self.save_btn.clicked.connect(self._save_dialog)
        strip.addWidget(self.save_btn)
        vlay.addLayout(strip)

        list_card = QtWidgets.QFrame()
        list_card.setObjectName("card")
        llay = QtWidgets.QVBoxLayout(list_card)
        llay.setContentsMargins(10, 8, 10, 8)
        llay.setSpacing(6)
        head = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Detections")
        title.setObjectName("panelTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.list_info = QtWidgets.QLabel("")
        self.list_info.setObjectName("secondary")
        head.addWidget(self.list_info)
        llay.addLayout(head)
        self.table = DetectionTable(th)
        self.table.detectionSelected.connect(self.select_detection)
        llay.addWidget(self.table, 1)

        upper = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
        upper.setChildrenCollapsible(False)
        upper.addWidget(video_card)
        upper.addWidget(list_card)
        upper.setStretchFactor(0, 5)
        upper.setStretchFactor(1, 4)
        upper.setSizes([760, 720])
        self.upper, self.video_card = upper, video_card
        self._upper_manual = False
        upper.splitterMoved.connect(lambda *_a: setattr(self, "_upper_manual", True))

        spec_card = QtWidgets.QFrame()
        spec_card.setObjectName("card")
        slay = QtWidgets.QVBoxLayout(spec_card)
        slay.setContentsMargins(0, 0, 0, 0)
        self.spectrum = SpectrumView(th)
        self.spectrum.detectionClicked.connect(self.select_detection)
        slay.addWidget(self.spectrum)

        main = QtWidgets.QSplitter(Qt.Orientation.Vertical)
        main.setChildrenCollapsible(False)
        main.addWidget(upper)
        main.addWidget(spec_card)
        main.setStretchFactor(0, 7)
        main.setStretchFactor(1, 3)
        main.setSizes([610, 250])
        main.splitterMoved.connect(lambda *_a: QtCore.QTimer.singleShot(0, self._fit_upper))
        root.addWidget(main, 1)

        self.source_label = QtWidgets.QLabel("")
        self.source_label.setObjectName("secondary")
        self.statusBar().addPermanentWidget(self.source_label)
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().setContentsMargins(0, 0, 12, 0)

    def _check_image(self) -> str:
        """A white tick for checked boxes, written once to a private temp dir."""
        self._tmp = tempfile.TemporaryDirectory(prefix="fpvscan-gui-")
        pm = QtGui.QPixmap(28, 28)
        pm.fill(Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        pen = QtGui.QPen(QtGui.QColor("#ffffff"), 4.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolyline(QtCore.QPointF(6, 15), QtCore.QPointF(12, 21), QtCore.QPointF(22, 8))
        p.end()
        path = os.path.join(self._tmp.name, "check.png")
        pm.save(path)
        return path.replace(os.sep, "/")

    def _apply_style(self) -> None:
        th = self.th
        tick = self._check_image()
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background: {th['plane']}; color: {th['text']}; }}
            QFrame#card {{ background: {th['surface']}; border: 1px solid rgba(255,255,255,0.10); border-radius: 6px; }}
            QFrame#card QWidget {{ background: {th['surface']}; }}
            QLabel {{ background: transparent; }}
            QLabel#secondary, QStatusBar QLabel {{ color: {th['text2']}; }}
            QLabel#panelTitle {{ font-weight: 600; }}
            QLabel#state {{ font-size: 11pt; }}
            QStatusBar {{ color: {th['text2']}; }}
            QStatusBar::item {{ border: none; }}
            QPushButton {{ background: {th['grid']}; border: 1px solid {th['axis']}; border-radius: 4px;
                           padding: 4px 12px; color: {th['text']}; }}
            QPushButton:hover {{ background: {th['axis']}; }}
            QPushButton:disabled {{ color: {th['trace2']}; border-color: {th['grid']}; }}
            QPushButton#primary {{ background: {th['trace']}; border-color: {th['trace']}; color: #ffffff;
                                   padding: 6px 22px; font-weight: 600; }}
            QComboBox, QSpinBox {{ background: {th['grid']}; border: 1px solid {th['axis']}; border-radius: 4px;
                                   padding: 2px 6px; color: {th['text']}; }}
            QComboBox QAbstractItemView {{ background: {th['surface']}; color: {th['text']};
                                           selection-background-color: {th['axis']}; }}
            QCheckBox {{ background: transparent; spacing: 6px; }}
            QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid {th['text2']};
                                    border-radius: 3px; background: {th['surface']}; }}
            QCheckBox::indicator:hover {{ border-color: {th['text']}; }}
            QCheckBox::indicator:checked {{ background: {th['trace']}; border-color: {th['trace']};
                                            image: url({tick}); }}
            QCheckBox::indicator:disabled {{ border-color: {th['axis']}; }}
            QProgressBar {{ background: {th['grid']}; border: none; border-radius: 3px; }}
            QProgressBar::chunk {{ background: {th['trace']}; border-radius: 3px; }}
            QTableWidget {{ background: {th['surface']}; border: none; outline: none;
                            selection-background-color: {th['grid']}; selection-color: {th['text']}; }}
            QTableWidget::item {{ padding: 0 4px; border: none; }}
            QTableWidget::item:selected {{ background: {th['axis']}; color: {th['text']}; }}
            QHeaderView::section {{ background: {th['surface']}; color: {th['text2']}; border: none;
                                    border-bottom: 1px solid {th['grid']}; padding: 4px 4px; }}
            QSplitter::handle {{ background: {th['plane']}; }}
            QSplitter::handle:horizontal {{ width: 8px; }}
            QSplitter::handle:vertical {{ height: 8px; }}
            QToolTip {{ background: {th['surface']}; color: {th['text']}; border: 1px solid {th['axis']}; }}
        """)

    # -- user actions ------------------------------------------------------------ #
    def _ranges(self) -> List[Tuple[float, float]]:
        return [rng for box, rng in self._band_boxes if box.isChecked()]

    def _on_bands(self, *_a) -> None:
        ranges = self._ranges()
        if ranges:
            self.worker.post("ranges", ranges)
        self._refresh()

    def _on_auto(self, *_a) -> None:
        self.worker.post("auto", float(self.auto_spin.value()) if self.auto_box.isChecked() else 0.0)

    def mode(self) -> str:
        return self.mode_box.currentData() or "quality"

    def set_mode(self, mode: str) -> None:
        self.mode_box.setCurrentIndex(MODES.index(mode) if mode in MODES else 0)
        self._on_mode()

    def _on_mode(self, *_a) -> None:
        mode = self.mode()
        self.mode_box.setToolTip("Viewer mode. " + MODE_HINTS.get(mode, ""))
        if hasattr(self, "worker"):
            self.worker.post("mode", mode)

    def rescan(self) -> None:
        if self.state in (ST_VIEWING, ST_IDLE) and self._ranges():
            self.worker.post("ranges", self._ranges())
            self.worker.post("scan")

    def retry(self) -> None:
        self.error_text = ""
        self.worker.post("ranges", self._ranges() or list(SCAN_RANGES.values()))
        self.worker.post("open")
        self._set_state(ST_CONNECTING)

    def select_detection(self, det: Optional[Detection]) -> None:
        """The user picked a signal in the list or the plot."""
        if self.state not in (ST_VIEWING, ST_IDLE) or det is self.selected:
            return
        self._set_selected(det)
        self.worker.post("select", det)

    def _set_selected(self, det: Optional[Detection]) -> None:
        if det is not self.selected:
            self.frame = None
            self.video.set_frame(None)
            self._stats = {}
        self.selected = det
        self._view_since = time.monotonic()
        self.table.select(det)
        self.spectrum.set_detections(self.table.detections(), det)
        self._refresh()

    def _save_dialog(self) -> None:
        if self.frame is None:
            return
        det = self.selected
        tag = f"{det.channel or 'feed'}_{det.fc / 1e6:.0f}MHz" if det is not None else "picture"
        name = f"fpv_{tag}_{time.strftime('%Y%m%d_%H%M%S')}.png"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save picture", os.path.join(self._save_dir, name),
                                                        "PNG image (*.png)")
        if path:
            self.save_picture(path)

    def save_picture(self, path: str) -> bool:
        """Write the picture currently shown to `path` (PNG)."""
        if self.frame is None:
            return False
        if not path.lower().endswith(".png"):
            path += ".png"
        try:
            from PIL import Image
            Image.fromarray(np.ascontiguousarray(self.frame.image)).save(path)
        except Exception as exc:
            self.statusBar().showMessage(f"Could not save the picture: {exc}", 8000)
            return False
        self._save_dir = os.path.dirname(os.path.abspath(path))
        self.statusBar().showMessage(f"Saved {path}", 6000)
        return True

    def save_screenshot(self, path: str) -> bool:
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        return bool(self.grab().save(path))

    # -- worker signals ----------------------------------------------------------- #
    def _set_state(self, state: str) -> None:
        self.state = state
        if state == ST_VIEWING:
            self._view_since = time.monotonic()
        self._refresh()

    def _on_state(self, state: str) -> None:
        if state == ST_SCANNING:
            self._scan_stage, self._scan_fraction = "sweep", 0.0
            self._fresh_list = False
            self.spectrum.set_ranges(self._scan_ranges_snapshot())
            self.spectrum.begin_sweep()
        self._set_state(state)

    def _scan_ranges_snapshot(self) -> List[Tuple[float, float]]:
        return self._ranges() or list(SCAN_RANGES.values())

    def _on_opened(self, desc: str) -> None:
        self._source = desc
        self._update_source()

    def _update_source(self) -> None:
        self.source_label.setText(" · ".join(t for t in (self._source, self._scan_info) if t))

    def _on_progress(self, stage: str, fraction: float, spectrum) -> None:
        self._scan_stage, self._scan_fraction = stage, fraction
        if spectrum is not None and stage == "sweep":
            self.spectrum.set_spectrum(spectrum)
            if not self._fresh_list:
                self.spectrum.set_detections([], None)     # the old washes belong to the previous sweep
        self._refresh()

    def _on_detection(self, det: Detection) -> None:
        dets = self.table.detections() if self._fresh_list else []
        self._fresh_list = True
        dets.append(det)
        self.table.set_detections(dets, None)
        self.spectrum.set_detections(dets, None)
        self._update_list_info(len(dets), final=False)

    def _on_scan_finished(self, result, target: Optional[Detection]) -> None:
        dets = list(result.detections)
        self._fresh_list = True
        self.spectrum.set_spectrum(result.spectrum)
        self.table.set_detections(dets, target)
        keep_picture = same_feed(target, self.selected) and target.kind == KIND_ANALOG
        if not keep_picture:
            self.frame = None
            self.video.set_frame(None)
            self._stats = {}
        self.selected = target
        self.spectrum.set_detections(dets, target)
        self._update_list_info(len(dets), final=True)
        secs = getattr(result, "sweep_seconds", 0.0) + getattr(result, "classify_seconds", 0.0)
        self._scan_info = f"last scan {time.strftime('%H:%M:%S')}, {secs:.1f} s"
        self._update_source()
        self._refresh()

    def _update_list_info(self, n: int, final: bool) -> None:
        n_an = sum(d.kind == KIND_ANALOG for d in self.table.detections())
        text = f"{n} signal{'s' if n != 1 else ''}, {n_an} analog video"
        self.list_info.setText(text if final else text + " so far")

    def _on_frame(self, frame: Frame, feed: Optional[Detection]) -> None:
        if self.state != ST_VIEWING or feed is not self.selected:
            return                                  # a late picture from the feed we just left
        self.frame = frame
        self._last_frame_t = time.monotonic()
        self.video.set_frame(frame.image)
        self._refresh()

    def _on_tick(self, stats: dict) -> None:
        self._stats = stats

    def _on_failed(self, message: str) -> None:
        self.error_text = message
        self.frame = None
        self.video.set_frame(None)

    # -- presentation ------------------------------------------------------------- #
    def _refresh(self) -> None:
        """Bring every state-dependent piece of the window up to date."""
        th, st, det = self.th, self.state, self.selected
        scanning = st == ST_SCANNING
        now = time.monotonic()

        # receiver state
        if st == ST_CONNECTING:
            dot, head, tail = th["text2"], "Connecting", "to the radio…"
        elif scanning:
            pct = f"{100 * self._scan_fraction:.0f}%"
            what = "classifying signals" if self._scan_stage in ("classify", "done") else f"sweep {pct}"
            paused = " · picture paused" if self.frame is not None else ""
            dot, head, tail = th["trace"], "Scanning", f"{what}{paused}"
        elif st == ST_VIEWING and det is not None:
            dot, head, tail = th["good"], "Viewing", describe(det)
        elif st == ST_ERROR:
            dot, head, tail = th["critical"], "Radio error", "not receiving"
        else:
            if det is not None:
                tail = f"{det.fc / 1e6:.0f} MHz is not analog video"
            elif self.table.rowCount():
                tail = "no analog video feed"
            else:
                tail = "nothing to view"
            dot, head = th["text2"], "Idle"
        self.state_label.setText(f'{_dot(dot)}&nbsp;&nbsp;<b>{head}</b>&nbsp;&nbsp;{tail}')
        self.progress.setVisible(scanning or st == ST_CONNECTING)
        if st == ST_CONNECTING:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 1000)
            done = 0.85 * self._scan_fraction if self._scan_stage == "sweep" else 0.85 + 0.15 * self._scan_fraction
            self.progress.setValue(int(1000 * (1.0 if self._scan_stage == "done" else done)))

        # controls
        ready = st in (ST_VIEWING, ST_IDLE)
        self.rescan_btn.setEnabled(ready and bool(self._ranges()))
        self.rescan_btn.setToolTip("Sweep the selected bands now (Ctrl+R)" if self._ranges()
                                   else "Select at least one band")
        self.table.setEnabled(ready)
        self.save_btn.setEnabled(self.frame is not None)
        self.retry_btn.setVisible(st == ST_ERROR)

        # picture area
        stale = st == ST_VIEWING and self.frame is not None and now - self._last_frame_t > STALE_S
        waiting = st == ST_VIEWING and self.frame is None
        if st == ST_ERROR:
            self.video.set_message(self.error_text or "Radio error.")
        elif st == ST_CONNECTING:
            self.video.set_message("Connecting to the radio…")
        elif scanning:
            self.video.set_message("Rescanning. The picture is paused." if self.frame is not None
                                   else "Scanning for signals…", dim=True)
        elif stale:
            self.video.set_message("No picture. The signal is too weak or has gone; still trying.", dim=True)
        elif waiting:
            late = now - self._view_since > 2 * STALE_S
            self.video.set_message(("No picture yet. The signal is too weak to lock; still trying." if late
                                    else f"Tuning to {describe(det)}…") if det is not None else "")
        elif st == ST_VIEWING:
            self.video.set_message("")
        elif det is not None:
            self.video.set_message(explain_no_picture(det))
        elif self.table.rowCount():
            n = self.table.rowCount()
            self.video.set_message("No analog video feed found.\n"
                                   f"{n} other signal{'s' if n != 1 else ''} detected: see the list.")
        else:
            self.video.set_message("No signals found in the scanned bands.")
        self._place_retry()

        # status line under the picture
        if st == ST_VIEWING and det is not None and self.frame is not None and not stale:
            fr = self.frame
            lock = (f'{_dot(th["good"])}&nbsp;Locked' if fr.locked else f'{_dot(th["warning"])}&nbsp;No lock')
            fps = self._stats.get("fps", 0.0)
            parts = [describe(det) if not fr.standard or det.standard else f"{describe(det)} · {fr.standard}",
                     lock, f"{fps:.1f} pictures/s" if fps > 0 else "– pictures/s",
                     "Colour" if fr.colour else "Mono"]
            self.video_status.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(parts))
        elif scanning and self.frame is not None and det is not None:
            self.video_status.setText(f"{describe(det)}&nbsp;&nbsp;·&nbsp;&nbsp;paused while scanning")
        elif st == ST_VIEWING and det is not None:
            self.video_status.setText(f"{describe(det)}&nbsp;&nbsp;·&nbsp;&nbsp;{_dot(th['warning'])}&nbsp;No picture")
        else:
            self.video_status.setText("No picture")

    def _place_retry(self) -> None:
        if self.retry_btn.isVisible():
            self.retry_btn.adjustSize()
            v = self.video
            lines = max(self.video.message().count("\n") + 1, 1)
            y = v.height() // 2 + 14 * lines + 18
            self.retry_btn.move((v.width() - self.retry_btn.width()) // 2,
                                min(y, v.height() - self.retry_btn.height() - 8))

    def _fit_upper(self) -> None:
        """The picture is 4:3 and bound by the height of its card, so width beyond
        that is black bars: hand it to the list instead (until the user drags the
        divider, after which their choice stands)."""
        if self._upper_manual:
            return
        total = self.upper.width() - self.upper.handleWidth()
        if total <= 0 or self.video.height() <= 0:
            return
        want = int(self.video.height() * 4 / 3) + 2
        floor = max(self.video_card.minimumSizeHint().width(), int(0.40 * total))
        w = max(min(want, int(0.66 * total)), floor)
        self.upper.setSizes([w, total - w])
        self._place_retry()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._fit_upper)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QtCore.QTimer.singleShot(0, self._fit_upper)
        self._place_retry()

    def closeEvent(self, event) -> None:
        self._watch.stop()
        self.worker.stop()
        # Normally the worker ends within one burst (about 0.1 s) and closes the
        # radio. If it is stuck inside a libiio call, do not hold the window open.
        self.worker.wait(2000)
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def make_app() -> QtWidgets.QApplication:
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("fpvscan")
    app.setStyle("Fusion")
    th = THEMES["dark"]
    pal = QtGui.QPalette()
    R, G = QtGui.QPalette.ColorRole, QtGui.QPalette.ColorGroup
    for role, colour in ((R.Window, th["plane"]), (R.WindowText, th["text"]), (R.Base, th["surface"]),
                         (R.AlternateBase, th["grid"]), (R.Text, th["text"]), (R.Button, th["grid"]),
                         (R.ButtonText, th["text"]), (R.BrightText, "#ffffff"), (R.Highlight, th["trace"]),
                         (R.HighlightedText, "#ffffff"), (R.ToolTipBase, th["surface"]), (R.ToolTipText, th["text"]),
                         (R.PlaceholderText, th["text2"]), (R.Light, th["axis"]), (R.Midlight, th["axis"]),
                         (R.Mid, th["grid"]), (R.Dark, th["plane"]), (R.Shadow, "#000000")):
        pal.setColor(role, QtGui.QColor(colour))
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(G.Disabled, role, QtGui.QColor(th["trace2"]))
    app.setPalette(pal)
    pg.setConfigOptions(antialias=True, foreground=THEMES["dark"]["text2"], background=THEMES["dark"]["surface"])
    return app


def main(args) -> int:
    """Run the window. With args.screenshot set, save a grab of the window
    after args.after seconds and exit."""
    try:
        parse_ranges(getattr(args, "band", None), getattr(args, "ranges", None))
    except ValueError as exc:
        print(f"fpvscan: {exc}", file=sys.stderr)
        return 2
    app = make_app()
    win = MainWindow(args)
    win.show()
    status = {"code": 0}
    shot = getattr(args, "screenshot", None)
    if shot:
        def grab():
            ok = win.save_screenshot(shot)
            print(f"Saved screenshot {shot}" if ok else f"Could not save screenshot {shot}", flush=True)
            status["code"] = 0 if ok else 1
            win.close()
        QtCore.QTimer.singleShot(int(1000 * max(float(getattr(args, "after", 12.0)), 0.1)), grab)
    app.exec()
    return status["code"]
