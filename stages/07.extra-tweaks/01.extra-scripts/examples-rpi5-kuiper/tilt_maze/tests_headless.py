"""Headless sanity checks for the physics + maze modules (no pygame needed).

    python3 tests_headless.py
"""
import numpy as np

import config
import maze as mazemod
import physics
from levels import LEVELS


def test_rolls_downhill():
    """A steady rightward+down tilt should move the ball right and down."""
    pos = np.array([300.0, 300.0])
    vel = np.zeros(2)
    tilt = (0.5, 0.5)
    for _ in range(60):  # ~0.5 s
        pos, vel = physics.step(pos, vel, tilt, config.PHYS_DT, walls=[])
    assert pos[0] > 300.0 and pos[1] > 300.0, pos
    speed = float(np.hypot(*vel))
    assert speed <= config.V_MAX + 1e-6, speed


def test_wall_blocks():
    """A ball driven into a wall must not end up inside it."""
    wall = (400.0, 0.0, 440.0, 600.0)  # vertical wall at x in [400, 440]
    pos = np.array([380.0, 300.0])
    vel = np.zeros(2)
    tilt = (1.0, 0.0)  # push hard toward +x
    for _ in range(240):
        pos, vel = physics.step(pos, vel, tilt, config.PHYS_DT, walls=[wall])
    assert pos[0] + config.BALL_R <= wall[0] + 0.5, pos


def test_friction_settles():
    """With zero tilt, a moving ball should slow toward rest."""
    pos = np.array([300.0, 300.0])
    vel = np.array([800.0, 0.0])
    for _ in range(600):
        pos, vel = physics.step(pos, vel, (0.0, 0.0), config.PHYS_DT, walls=[])
    assert float(np.hypot(*vel)) < 5.0, vel


def test_all_levels_parse():
    for i, src in enumerate(LEVELS):
        m = mazemod.parse(src)
        assert m["start"] is not None and m["goal"] is not None, i
        assert m["walls"], i


if __name__ == "__main__":
    for fn in [test_rolls_downhill, test_wall_blocks,
               test_friction_settles, test_all_levels_parse]:
        fn()
        print(f"ok  {fn.__name__}")
    print("all headless tests passed")
