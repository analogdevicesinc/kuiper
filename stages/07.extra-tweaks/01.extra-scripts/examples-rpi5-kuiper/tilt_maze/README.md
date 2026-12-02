# Tilt Maze — an ADI DataX demo

Roll a ball through a maze by **tilting the board**. The controller is an
**ADXL355** accelerometer on a **Cora Z7S**; the game runs on a **Raspberry Pi 5**
and reads the sensor over the **libiio network backend** (`ip:analog.local`).

The whole point: the sensor lives on a *different computer across the cable*,
and the only line that connects them is

```python
dev = adi.adxl355(uri="ip:analog.local")
```

That exact line would also work with `local:`, `usb:…`, or `serial:…` to a
no-OS micro running tinyiiod — one app, any backend. That's DataX.

## Hardware

- **Pi 5** (Kuiper 2 arm64) — workstation, runs this game, HDMI display.
- **Cora Z7S + ADXL355** (PMOD) — runs Kuiper + `iiod`.
- A **direct ethernet cable** between them. No router/DHCP needed: mDNS
  (`analog.local`) rides on link-local addressing, so every identical kit uses
  the *same* URI with zero per-seat configuration.

Verify the link from the Pi before running:

```bash
ping analog.local
iio_info -u ip:analog.local      # should list the adxl355 context
```

If the name doesn't resolve, check the Cora's hostname (`hostname` on the board,
or `avahi-browse -art` from the Pi) and pass it with `--uri`.

## Install (on the Pi 5)

Kuiper 2 is Debian 13 ("externally managed", PEP 668), so **install with `apt`,
not pip** — and run with the system `python3` (no venv needed):

```bash
sudo apt update
sudo apt install -y python3-pygame python3-numpy
# pyadi-iio and python3-libiio ship with Kuiper; verify:
python3 -c "import adi; print('pyadi', adi.__version__)"
```

`python3-pygame` is usually **not** in Kuiper's repo, so install pygame in a
venv that inherits the system libs (adi/iio/numpy) and can reach PyPI. Use
`pygame-ce` — it has Python 3.13 / aarch64 wheels; classic `pygame` may build
from source here.

## Run

```bash
python3 game.py                       # uses ip:analog.local
python3 game.py --uri ip:192.168.2.1  # explicit address
python3 game.py --uri local:          # ADXL355 attached directly to the Pi
```

No board handy? Drive it with the keyboard (arrow keys / WASD):

```bash
python3 game.py --sim
python3 game.py --fullscreen     # booth mode; fills the HDMI screen
```

The window is sized once and each level is scaled to fit it (centered,
letterboxed), so levels of different sizes never clip or resize the window.

**Controls:** tilt to roll · `SPACE` start / next level · `R` recalibrate ·
`ESC` quit. On start, hold the board the way you'll play and press `SPACE` — that
pose becomes "centered."

## Tuning the feel

All knobs live in `config.py`. The ones you'll actually touch against a board:

| Knob | Effect |
| --- | --- |
| `AXIS_X/Y`, `SIGN_X/Y` | map the PMOD's physical orientation to screen axes |
| `WORLD_G` | overall sensitivity / how steep "downhill" feels |
| `FRICTION` | higher = easier to stop (less "ice") |
| `EMA_ALPHA` | higher = snappier but jitterier |
| `V_MAX`, `RESTITUTION`, `DEADZONE` | speed cap, wall bounce, resting drift |

Budget ~15 min on first bring-up: fix the axis map (tilt right → ball right),
then dial `WORLD_G`/`FRICTION` until it feels like a real labyrinth.

## Files

- `config.py` — all tunables
- `sensor.py` — `TiltReader` (threaded pyadi + calibration + auto-reconnect), `SimReader`
- `physics.py` — integration + circle/rect collision (pure numpy)
- `maze.py`, `levels.py` — ASCII mazes → geometry
- `game.py` — pygame app + state machine
- `tests_headless.py` — physics/maze checks that need no display

## Dev checks (no display, no hardware)

```bash
python3 tests_headless.py
python3 game.py --selftest-frames 120   # runs the full game headless in sim
```
