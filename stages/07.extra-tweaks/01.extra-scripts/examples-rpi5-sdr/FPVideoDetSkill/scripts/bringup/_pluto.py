"""Minimal ADALM-Pluto access for the bring-up scripts.

Stands alone on purpose: these scripts are run before the project exists, and
they stay useful afterwards for diagnosing the radio without the application.
Receive only: no transmit attribute is written and no transmit buffer is made.
"""
from __future__ import annotations

import sys
import time

import numpy as np

DEFAULT_URI = "ip:192.168.2.1"

# 5.8 GHz FPV channel centres in MHz, for naming what a sweep finds.
BANDS = {
    "A": (5865, 5845, 5825, 5805, 5785, 5765, 5745, 5725),
    "B": (5733, 5752, 5771, 5790, 5809, 5828, 5847, 5866),
    "E": (5705, 5685, 5665, 5645, 5885, 5905, 5925, 5945),
    "F": (5740, 5760, 5780, 5800, 5820, 5840, 5860, 5880),
    "R": (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917),
    "L": (5362, 5399, 5436, 5473, 5510, 5547, 5584, 5621),
}
SCAN_RANGES = {"5.8G": (5325e6, 5975e6), "2.4G": (2360e6, 2520e6), "1.2G": (1040e6, 1400e6)}


def nearest_channel(f_hz: float, max_offset_mhz: float = 6.0):
    best = None
    for band, freqs in BANDS.items():
        for i, f in enumerate(freqs, start=1):
            d = abs(f - f_hz / 1e6)
            if d <= max_offset_mhz and (best is None or d < best[0]):
                best = (d, f"{band}{i}", f)
    return (best[1], best[2]) if best else (None, None)


def check_uri(uri: str) -> None:
    backend, _, address = uri.partition(":")
    if backend not in ("ip", "usb") or not address.strip():
        sys.exit(f"URI {uri!r} must name one device explicitly, e.g. {DEFAULT_URI} or usb:1.2.5 "
                 f"(run scripts/find_pluto.sh). A bare 'ip:' would let libiio pick a device on the network.")


class Pluto:
    def __init__(self, uri: str = DEFAULT_URI):
        check_uri(uri)
        try:
            import iio
        except ImportError:
            sys.exit("pylibiio is not installed in this Python. Activate the project's virtual environment "
                     "(step 2 of SKILL.md) and run again.")
        self.iio, self.uri = iio, uri
        try:
            self.ctx = iio.Context(uri)
        except Exception as exc:
            sys.exit(f"could not open {uri}: {exc}\nRun scripts/find_pluto.sh; see troubleshooting.md, 'Pluto not found'.")
        model = self.ctx.attrs.get("hw_model", "")
        if "Pluto" not in model:
            sys.exit(f"{uri} is not an ADALM-Pluto (hw_model={model!r}); refusing to use it")
        self.model = model
        self.serial = self.ctx.attrs.get("hw_serial", "")
        self.phy = self.ctx.find_device("ad9361-phy")
        self.rx = self.ctx.find_device("cf-ad9361-lpc")
        self.rxlo = self.phy.find_channel("altvoltage0", True)     # RX LO
        self.rxch = self.phy.find_channel("voltage0", False)       # RX input channel
        for name in ("voltage0", "voltage1"):
            self.rx.find_channel(name, False).enabled = True
        # Explicit receive-side state: never inherit what an earlier session left behind
        # (a powered-down LO or a 1.5 MHz bandwidth silently ruins a capture).
        self.rxlo.attrs["powerdown"].value = "0"
        self.rxch.attrs["gain_control_mode"].value = "manual"
        self.fs = 0.0

    def tune(self, fc: float, fs: float, bw: float, gain=None) -> None:
        self.rxch.attrs["sampling_frequency"].value = str(int(round(fs)))
        self.rxch.attrs["rf_bandwidth"].value = str(int(round(bw)))
        self.rxlo.attrs["frequency"].value = str(int(round(fc)))
        if gain is not None:
            self.set_gain(gain)
        self.fs = float(self.rxch.attrs["sampling_frequency"].value)

    def set_gain(self, gain: float) -> float:
        self.rxch.attrs["hardwaregain"].value = str(int(round(gain)))
        return float(self.rxch.attrs["hardwaregain"].value.split()[0])

    def grab(self, n: int) -> np.ndarray:
        """n contiguous samples as int16 [n, 2], taken after this call.

        A new buffer every time: after a retune or a gain change the buffers the
        kernel has already queued still hold samples from the old settings.
        """
        for _ in range(3):
            buf = self.iio.Buffer(self.rx, int(n), False)
            buf.refill()
            raw = np.frombuffer(buf.read(), dtype=np.int16).copy()
            del buf
            if raw.size >= 2 * n:
                return raw.reshape(-1, 2)
        sys.exit(f"the Pluto returned {raw.size // 2} of {n} samples three times in a row")

    def usb_twin(self):
        """URI of this same Pluto on the local USB bus (matched by serial), or None.
        Only the USB bus is enumerated; the network is never scanned."""
        iio = self.iio
        try:
            from ctypes import POINTER, byref
            ptr = POINTER(iio._ContextInfoPtr)()
            scan = iio._create_scan_context(b"usb", 0)
            try:
                count = iio._get_context_info_list(scan, byref(ptr))
                try:
                    for i in range(count):
                        uri = iio._context_info_get_uri(ptr[i]).decode("ascii", "replace")
                        desc = iio._context_info_get_description(ptr[i]).decode("ascii", "replace")
                        if uri.startswith("usb:") and self.serial and self.serial in desc:
                            return uri
                finally:
                    iio._context_info_list_free(ptr)
            finally:
                iio._destroy_scan_context(scan)
        except Exception:
            pass
        return None


def to_complex(raw: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(raw, dtype=np.int16).reshape(-1).astype(np.float32).view(np.complex64)


def pick_gain(radio: Pluto, target: float = 500.0, verbose: bool = True) -> float:
    """Sweep the gain and return the one that puts the signal peak near -12 dBFS."""
    best, table = 0.0, []
    for g in (0, 10, 20, 30, 40, 50, 60, 70):
        try:
            actual = radio.set_gain(g)
        except Exception:
            break
        time.sleep(0.03)
        x = radio.grab(1 << 15)
        peak = float(np.percentile(np.abs(x), 99.9))
        clipped = int(np.abs(x).max()) >= 2040
        table.append((actual, peak, clipped))
        if verbose:
            print(f"  gain {actual:4.0f} dB: peak {peak:7.1f} counts{'  CLIPPED' if clipped else ''}")
        if not clipped and peak <= 2.0 * target:
            best = actual
        if clipped or actual < g:      # clipped, or the band's maximum gain was reached
            break
    return best
