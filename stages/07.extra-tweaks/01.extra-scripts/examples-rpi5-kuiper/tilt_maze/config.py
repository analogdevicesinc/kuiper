"""Tunable constants for the tilt-maze prototype.

Everything you will touch while dialing in the "feel" against a real board
lives here. World units are pixels; the maze is laid out in pixels directly.
"""

# ---------------------------------------------------------------------------
# Sensor / DataX
# ---------------------------------------------------------------------------
DEFAULT_URI = "ip:analog.local"   # Cora Z7S over the direct ethernet link.
SAMPLE_RATE = 500                 # ADXL355 output data rate (Hz).
RX_BUFFER = 16                    # samples per rx(); update rate ~= fs / buf.
G = 9.80665                       # m/s^2, to normalize SI accel into sin(angle).

# ---------------------------------------------------------------------------
# Control feel (sensor -> tilt mapping)
# ---------------------------------------------------------------------------
EMA_ALPHA = 0.25                  # low-pass weight; higher = snappier/jitterier.
DEADZONE = 0.025                  # as a fraction of g; kills resting drift.
CAL_SAMPLES = 8                   # rx() buffers averaged during calibration.

# Map accelerometer axes -> screen axes. Lock these in at bring-up from how the
# ADXL355 PMOD is physically mounted. AXIS_* pick the IIO channel; SIGN_* orient
# it (screen-y grows downward, hence -1 by default).
AXIS_X = 0
AXIS_Y = 1
SIGN_X = 1.0
SIGN_Y = -1.0

# ---------------------------------------------------------------------------
# Physics (world units == pixels)
# ---------------------------------------------------------------------------
PHYS_HZ = 120
PHYS_DT = 1.0 / PHYS_HZ
WORLD_G = 2600.0                  # px/s^2 at full tilt (sin == 1).
FRICTION = 2.5                    # 1/s velocity damping; higher = easier to stop.
V_MAX = 1400.0                    # px/s speed cap (also prevents tunnelling).
RESTITUTION = 0.15                # wall bounciness, 0 (dead) .. 1 (bouncy).
BALL_R = 14                       # px.

# ---------------------------------------------------------------------------
# Board geometry / rendering
# ---------------------------------------------------------------------------
CELL = 56                         # px per maze cell.
MARGIN = 40                       # px window padding around the maze.
FPS = 60
HOLE_R = 20
GOAL_R = 22
FALL_FREEZE = 0.6                 # s to show the fall before resetting the ball.

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------
C_BG = (14, 16, 22)
C_WALL = (60, 70, 96)
C_WALL_HI = (92, 106, 142)
C_FLOOR = (22, 26, 36)
C_BALL = (90, 200, 255)
C_BALL_HI = (210, 245, 255)
C_HOLE = (6, 7, 10)
C_GOAL = (80, 230, 140)
C_TEXT = (226, 231, 240)
C_DIM = (150, 158, 172)
C_WARN = (255, 176, 64)
C_BAD = (255, 92, 92)
C_OK = (96, 226, 150)
