"""Pure-numpy physics: integration + circle-vs-rect collision.

Kept free of pygame so it can be unit-tested headlessly. Positions and
velocities are numpy arrays of shape (2,) in pixel space. Walls are
(left, top, right, bottom) tuples.
"""
import math

import numpy as np

import config


def integrate(pos, vel, accel, dt):
    """Semi-implicit Euler with linear damping and a speed cap."""
    vel = vel + accel * dt
    vel = vel * max(0.0, 1.0 - config.FRICTION * dt)
    speed = float(math.hypot(vel[0], vel[1]))
    if speed > config.V_MAX:
        vel = vel * (config.V_MAX / speed)
    pos = pos + vel * dt
    return pos, vel


def resolve_wall(pos, vel, r, rect):
    """Push a circle of radius r out of an axis-aligned rect and kill the
    inbound normal velocity (with restitution)."""
    left, top, right, bottom = rect
    nx = min(max(pos[0], left), right)        # nearest point on rect
    ny = min(max(pos[1], top), bottom)
    dx = pos[0] - nx
    dy = pos[1] - ny
    d2 = dx * dx + dy * dy
    if d2 >= r * r:
        return pos, vel

    if d2 > 1e-9:
        d = math.sqrt(d2)
        n = np.array([dx / d, dy / d])
        push = r - d
    else:
        # Center is inside the rect: resolve along the minimum-penetration axis.
        pens = (pos[0] - left, right - pos[0], pos[1] - top, bottom - pos[1])
        normals = ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0))
        i = int(np.argmin(pens))
        n = np.array(normals[i])
        push = pens[i] + r

    pos = pos + n * push
    vn = float(vel[0] * n[0] + vel[1] * n[1])
    if vn < 0.0:
        vel = vel - n * ((1.0 + config.RESTITUTION) * vn)
    return pos, vel


def step(pos, vel, tilt, dt, walls):
    """Advance one physics tick. ``tilt`` is (tx, ty) ~ sin(angle) in [-1, 1].

    Substeps when the ball is moving fast enough to skip past a wall in one
    tick, so thin walls can't be tunnelled through.
    """
    accel = np.array([config.WORLD_G * tilt[0], config.WORLD_G * tilt[1]])
    speed = float(math.hypot(vel[0], vel[1]))
    k = max(1, int(math.ceil(speed * dt / max(1.0, config.BALL_R))))
    sub = dt / k
    for _ in range(k):
        pos, vel = integrate(pos, vel, accel, sub)
        for w in walls:
            pos, vel = resolve_wall(pos, vel, config.BALL_R, w)
    return pos, vel


def within(pos, center, radius):
    """True if ``pos`` is within ``radius`` of ``center``."""
    return float(math.hypot(pos[0] - center[0], pos[1] - center[1])) < radius
