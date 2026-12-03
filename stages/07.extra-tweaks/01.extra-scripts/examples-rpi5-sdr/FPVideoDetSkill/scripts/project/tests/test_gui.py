"""GUI tests: the window is driven offscreen against the simulated radio."""
import argparse
import os
import time

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest.importorskip("PyQt6.QtWidgets")
pytest.importorskip("pyqtgraph")

from PyQt6 import QtCore  # noqa: E402

from fpvscan import gui  # noqa: E402
from fpvscan.types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER  # noqa: E402


def make_args(**kw):
    d = dict(uri=None, sim=True, replay=None, band=["5.8G"], ranges=None, verbose=False, mode="quality",
             screenshot=None, after=12.0, realtime=False)
    d.update(kw)
    return argparse.Namespace(**d)


def wait_for(app, cond, timeout=40.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def app():
    return gui.make_app()


@pytest.fixture
def window(app):
    made = []

    def factory(**kw):
        win = gui.MainWindow(make_args(**kw))
        win.show()
        made.append(win)
        return win

    yield factory
    for win in made:
        win.close()
    app.processEvents()


def viewing(win):
    return win.state == gui.ST_VIEWING and win.frame is not None


def test_scan_then_view_strongest_feed(app, window, tmp_path):
    win = window()
    assert wait_for(app, lambda: viewing(win)), f"no picture; state={win.state} {win.error_text}"
    dets = win.table.detections()
    analog = [d for d in dets if d.kind == KIND_ANALOG]
    assert {d.standard for d in analog} == {"NTSC", "PAL"}
    assert win.selected is max(analog, key=lambda d: d.snr_db)        # strongest analog feed picked by itself
    assert win.selected.channel == "R3"
    assert win.frame.image.shape == (480, 640, 3) and win.frame.locked
    assert "Viewing" in win.state_label.text() and "R3" in win.state_label.text()
    assert win.video.message() == ""
    assert wait_for(app, lambda: "pictures/s" in win.video_status.text() and "Locked" in win.video_status.text())
    assert len(win.spectrum._panels) == 1 and len(win.spectrum._panels[0].x) > 1000

    shot = tmp_path / "window.png"
    assert win.save_screenshot(str(shot)) and shot.stat().st_size > 20000
    pic = tmp_path / "picture"
    assert win.save_picture(str(pic)) and (tmp_path / "picture.png").stat().st_size > 5000


def test_non_video_selection_explains_itself(app, window):
    win = window()
    assert wait_for(app, lambda: viewing(win))
    dets = win.table.detections()
    digital = next(d for d in dets if d.kind == KIND_DIGITAL)
    win.select_detection(digital)
    assert wait_for(app, lambda: win.state == gui.ST_IDLE)
    for _ in range(40):                       # late pictures from the old feed must not come back
        app.processEvents()
        time.sleep(0.005)
    assert win.frame is None and not win.video.has_picture()
    assert "not decoded" in win.video.message() and "5800 MHz" in win.video.message()
    assert "Idle" in win.state_label.text()
    assert not win.save_btn.isEnabled()

    other = next(d for d in dets if d.kind == KIND_OTHER)
    win.select_detection(other)
    assert wait_for(app, lambda: "Not a video signal" in win.video.message())

    # clicking a feed in the spectrum selects it and the picture comes back
    pal = next(d for d in dets if d.kind == KIND_ANALOG and d.standard == "PAL")
    assert win.spectrum.detection_at(pal.fc) is pal
    win.spectrum.detectionClicked.emit(pal)
    assert wait_for(app, lambda: viewing(win) and win.selected is pal)
    assert win.frame.image.shape == (576, 768, 3)


def test_rescan_keeps_the_feed_and_modes_apply(app, window):
    win = window()
    assert wait_for(app, lambda: viewing(win))
    pal = next(d for d in win.table.detections() if d.standard == "PAL")
    win.select_detection(pal)
    assert wait_for(app, lambda: viewing(win) and win.selected is pal)

    win.set_mode("fast")
    win.colour_box.setChecked(False)
    assert wait_for(app, lambda: viewing(win) and not win.frame.colour and "Mono" in win.video_status.text())

    seen = []
    win.worker.stateChanged.connect(seen.append)
    win.rescan()
    assert wait_for(app, lambda: gui.ST_SCANNING in seen)
    assert wait_for(app, lambda: win.state == gui.ST_VIEWING and win.selected is not pal)
    assert win.selected.standard == "PAL" and abs(win.selected.fc - pal.fc) < gui.MATCH_HZ
    assert wait_for(app, lambda: viewing(win))


def test_auto_rescan(app, window):
    win = window()
    assert wait_for(app, lambda: viewing(win))
    seen = []
    win.worker.stateChanged.connect(seen.append)
    win.worker.post("auto", 0.5)
    assert wait_for(app, lambda: seen.count(gui.ST_SCANNING) >= 2, timeout=30)
    win.worker.post("auto", 0.0)
    assert wait_for(app, lambda: viewing(win))


def test_no_feed_is_said_plainly(app, window):
    win = window(band=["1.2G"])               # nothing transmits there in the simulated scene
    assert wait_for(app, lambda: win.state == gui.ST_IDLE and win._scan_stage == "done")
    assert win.table.rowCount() == 0
    assert win.video.message() == "No signals found in the scanned bands."

    win2 = window(band=["2.4G"])              # Wi-Fi and Bluetooth only
    assert wait_for(app, lambda: win2.state == gui.ST_IDLE and win2._scan_stage == "done")
    assert win2.table.rowCount() >= 1
    assert win2.video.message().startswith("No analog video feed found.")


def test_radio_errors_are_readable_and_retry_works(app, window, monkeypatch):
    real_make = gui.make_radio
    plan = {"fail_open": True, "break_after": None}

    class Flaky:
        """A radio that can be 'unplugged' after a number of captures."""

        def __init__(self, inner):
            self.inner, self.limits, self.count = inner, inner.limits, 0

        def capture(self, *a, **kw):
            self.count += 1
            if plan["break_after"] is not None and self.count > plan["break_after"]:
                raise OSError(19, "No such device")
            return self.inner.capture(*a, **kw)

        def close(self):
            self.inner.close()

    def fake_make(args):
        if plan["fail_open"]:
            raise RuntimeError("no IIO context at that address")
        radio, desc = real_make(args)
        return Flaky(radio), desc

    monkeypatch.setattr(gui, "make_radio", fake_make)
    win = window()
    assert wait_for(app, lambda: win.state == gui.ST_ERROR)
    assert "Could not start the signal source" in win.video.message()
    assert "no IIO context at that address" in win.video.message()
    assert win.retry_btn.isVisible() and not win.rescan_btn.isEnabled()
    assert "Radio error" in win.state_label.text()

    plan["fail_open"] = False                  # plugged in again
    win.retry_btn.click()
    assert wait_for(app, lambda: viewing(win))
    assert not win.retry_btn.isVisible()

    plan["break_after"] = 0                    # unplugged while viewing
    assert wait_for(app, lambda: win.state == gui.ST_ERROR)
    assert "stopped responding" in win.video.message() and "No such device" in win.video.message()
    assert win.retry_btn.isVisible() and win.frame is None

    plan["break_after"] = None
    win.retry()
    assert wait_for(app, lambda: viewing(win))


def test_closing_stops_the_worker(app, window):
    win = window()
    assert wait_for(app, lambda: viewing(win))
    t0 = time.monotonic()
    win.close()
    assert time.monotonic() - t0 < 2.0
    assert win.worker.wait(100)
    assert win.worker._session is None        # the radio was closed


def test_main_screenshot_mode(app, tmp_path):
    shot = tmp_path / "shot.png"
    code = gui.main(make_args(screenshot=str(shot), after=4.0))
    assert code == 0 and shot.stat().st_size > 20000


def test_band_selection_applies_to_the_next_scan(app, window):
    win = window(band=None)                    # all three bands
    assert wait_for(app, lambda: viewing(win))
    assert len(win.spectrum._panels) == 3
    assert [box.isChecked() for box, _ in win._band_boxes] == [True, True, True]
    for box, rng in win._band_boxes:
        if rng[0] < 5e9:
            box.setChecked(False)              # keep 5.8 GHz only
    assert len(win.spectrum._panels) == 3      # nothing changes until the next scan
    win.rescan()
    assert wait_for(app, lambda: win.state == gui.ST_SCANNING)
    assert wait_for(app, lambda: viewing(win))
    assert len(win.spectrum._panels) == 1
    assert all(d.fc > 5e9 for d in win.table.detections())
    for box, _ in win._band_boxes:
        box.setChecked(False)
    assert not win.rescan_btn.isEnabled()      # nothing to scan


def test_click_in_the_spectrum_selects_the_signal(app, window):
    win = window()
    assert wait_for(app, lambda: viewing(win))
    for _ in range(20):
        app.processEvents()
    pal = next(d for d in win.table.detections() if d.standard == "PAL")
    panel = win.spectrum._panels[0]
    vb = panel.plot.getViewBox()

    class Click:
        def __init__(self, f_mhz, double=False):
            self._pos, self._double = vb.mapViewToScene(QtCore.QPointF(f_mhz, -80.0)), double

        def button(self):
            return QtCore.Qt.MouseButton.LeftButton

        def scenePos(self):
            return self._pos

        def double(self):
            return self._double

    win.spectrum._on_move([Click(pal.fc / 1e6).scenePos()])
    assert "MHz" in win.spectrum.readout.text() and "A1" in win.spectrum.readout.text()
    win.spectrum._on_click(Click(5650.0))                  # empty spectrum: nothing happens
    assert win.selected is not pal
    win.spectrum._on_click(Click(pal.fc / 1e6))
    assert wait_for(app, lambda: viewing(win) and win.selected is pal)
    panel.plot.setXRange(5700, 5760, padding=0)
    win.spectrum._on_click(Click(5730.0, double=True))     # double click restores the whole band
    lo, hi = vb.viewRange()[0]
    assert abs(lo - 5325) < 1 and abs(hi - 5975) < 1


def test_lost_signal_is_reported(app, window, monkeypatch):
    import numpy as np

    from fpvscan.types import Capture
    real_make = gui.make_radio
    gone = {"now": False}

    class Fading:
        def __init__(self, inner):
            self.inner, self.limits = inner, inner.limits

        def capture(self, fc, fs, bw, n, gain=None, fresh=True):
            if gone["now"]:
                rng = np.random.default_rng(0)
                iq = (rng.standard_normal(int(n)) + 1j * rng.standard_normal(int(n))).astype(np.complex64) * 20
                return Capture(iq=iq, fc=fc, fs=fs, bw=bw, gain=60.0)
            return self.inner.capture(fc, fs, bw, n, gain=gain, fresh=fresh)

        def close(self):
            self.inner.close()

    def fake_make(args):
        radio, desc = real_make(args)
        return Fading(radio), desc

    monkeypatch.setattr(gui, "make_radio", fake_make)
    monkeypatch.setattr(gui, "STALE_S", 0.4)
    win = window()
    assert wait_for(app, lambda: viewing(win))
    gone["now"] = True                         # transmitter switched off
    assert wait_for(app, lambda: win.video.message().startswith("No picture"), timeout=15)
    assert "No picture" in win.video_status.text()
    assert win.state == gui.ST_VIEWING         # still trying
    gone["now"] = False
    assert wait_for(app, lambda: win.video.message() == "", timeout=15)
