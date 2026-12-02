"""Sensor acquisition.

``TiltReader`` reads the ADXL355 on the Cora over the libiio network backend
in a background thread and exposes a smoothed, calibrated tilt in ~[-1, 1].
``SimReader`` provides the same interface from the keyboard so the game runs
with no hardware attached.

Both are duck-typed: the game only needs ``.connected``, ``.calibrating``,
``.tilt()``, ``.calibrate()``, ``.start()`` and ``.stop()``. ``SimReader``
additionally has ``.update(pressed)``.
"""
import math
import threading
import time

import numpy as np

import config


def _deadzone(v, dz=config.DEADZONE):
    if abs(v) < dz:
        return 0.0
    return v - math.copysign(dz, v)


def _set_odr(dev, fs):
    """Set the output data rate across pyadi naming variants; the ADXL355
    picks the nearest supported discrete rate. Non-fatal if unsupported."""
    for attr in ("sampling_frequency", "sample_rate"):
        if hasattr(dev, attr):
            try:
                setattr(dev, attr, fs)
                return
            except Exception:
                pass


class TiltReader:
    """Background ADXL355 reader over ``ip:<host>`` (hostname is fine)."""

    def __init__(self, uri=config.DEFAULT_URI,
                 fs=config.SAMPLE_RATE, buf=config.RX_BUFFER):
        self.uri = uri
        self.fs = fs
        self.buf = buf
        self.connected = False
        self.calibrating = False
        self.last_error = ""
        self._latest = (0.0, 0.0)
        self._lock = threading.Lock()
        self._offset = np.zeros(3)
        self._filt = np.zeros(3)
        self._cal_remaining = 0
        self._cal_accum = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run,
                                        name="TiltReader", daemon=True)

    # -- public API ---------------------------------------------------------
    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def tilt(self):
        with self._lock:
            return self._latest

    def calibrate(self):
        """Request the thread to zero the current resting pose."""
        self.calibrating = True
        self._cal_accum = []
        self._cal_remaining = config.CAL_SAMPLES

    # -- worker -------------------------------------------------------------
    def _run(self):
        import adi  # lazy: sim mode needs no pyadi-iio / libiio.

        while not self._stop.is_set():
            dev = None
            try:
                dev = adi.adxl355(uri=self.uri)
                _set_odr(dev, self.fs)               # name differs by version
                dev.rx_output_type = "SI"            # m/s^2
                dev.rx_enabled_channels = [0, 1, 2]  # x, y, z
                dev.rx_buffer_size = self.buf
                self.last_error = ""
                self.connected = True

                while not self._stop.is_set():
                    # Averaging the buffer denoises and paces the loop.
                    accel = np.asarray(dev.rx(), dtype=float).mean(axis=1)

                    if self._cal_remaining > 0:
                        self._cal_accum.append(accel.copy())
                        self._cal_remaining -= 1
                        if self._cal_remaining == 0:
                            self._offset = np.mean(self._cal_accum, axis=0)
                            self._cal_accum = []
                            self.calibrating = False

                    centered = accel - self._offset
                    a = config.EMA_ALPHA
                    self._filt = a * centered + (1.0 - a) * self._filt

                    tx = _deadzone(self._filt[config.AXIS_X] * config.SIGN_X / config.G)
                    ty = _deadzone(self._filt[config.AXIS_Y] * config.SIGN_Y / config.G)
                    with self._lock:
                        self._latest = (float(tx), float(ty))
            except Exception as exc:  # noqa: BLE001 - surface any libiio fault
                self.connected = False
                self.last_error = str(exc)
                time.sleep(0.5)       # back off, then reconnect
            finally:
                if dev is not None:
                    try:
                        dev.rx_destroy_buffer()
                    except Exception:
                        pass


class SimReader:
    """Keyboard stand-in so the game runs with no Cora. Arrow keys / WASD."""

    def __init__(self, max_tilt=0.6):
        self.connected = True
        self.calibrating = False
        self.last_error = ""
        self.max_tilt = max_tilt
        self._filt = np.zeros(2)

    def start(self):
        return self

    def stop(self):
        pass

    def calibrate(self):
        self._filt = np.zeros(2)

    def update(self, pressed):
        import pygame
        tx = (1.0 if (pressed[pygame.K_RIGHT] or pressed[pygame.K_d]) else 0.0) \
            - (1.0 if (pressed[pygame.K_LEFT] or pressed[pygame.K_a]) else 0.0)
        ty = (1.0 if (pressed[pygame.K_DOWN] or pressed[pygame.K_s]) else 0.0) \
            - (1.0 if (pressed[pygame.K_UP] or pressed[pygame.K_w]) else 0.0)
        target = np.array([tx, ty]) * self.max_tilt
        a = config.EMA_ALPHA
        self._filt = a * target + (1.0 - a) * self._filt

    def tilt(self):
        return (float(self._filt[0]), float(self._filt[1]))
