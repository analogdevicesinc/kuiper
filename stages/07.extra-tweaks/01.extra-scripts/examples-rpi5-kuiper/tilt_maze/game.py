#!/usr/bin/env python3
"""Tilt-maze: roll a ball to the goal by tilting the ADXL355 on the Cora.

The controller (ADXL355) lives on the Cora at the edge; this game runs on the
Raspberry Pi 5 and reaches the sensor over the libiio network backend -- the
same one line of code would work locally, over USB, or to a no-OS micro. That
is the ADI DataX story made physical.

Run on the Pi with a board attached:
    python3 game.py --uri ip:analog.local

Try it with no hardware (arrow keys / WASD):
    python3 game.py --sim
"""
import argparse
import os
import sys
import time

import numpy as np

import config
import maze as mazemod
import physics
from levels import LEVELS

# States
CALIBRATE, PLAYING, FALLEN, WON = "calibrate", "playing", "fallen", "won"


class Game:
    def __init__(self, reader, fullscreen=False, start_level=0):
        import pygame
        self.pygame = pygame
        self.reader = reader
        self.level_idx = start_level % len(LEVELS)

        pygame.init()
        pygame.display.set_caption("Tilt Maze - ADI DataX")
        flags = pygame.FULLSCREEN if fullscreen else 0
        self.screen = pygame.display.set_mode(
            self._window_size(fullscreen), flags)
        self.clock = pygame.time.Clock()
        self.font, self.big = self._load_fonts()
        self._load_level(self.level_idx)

        self.state = CALIBRATE
        self._cal_started = False
        self._accum = 0.0
        self._fall_at = 0.0
        self._falls = 0
        self._t0 = 0.0
        self._win_time = 0.0

    def _load_fonts(self):
        """Load fonts, degrading to no-op renderers if the font module or
        SDL_ttf is unavailable (keeps the game running without text)."""
        pygame = self.pygame
        try:
            pygame.font.init()
            return (pygame.font.SysFont("dejavusansmono", 18),
                    pygame.font.SysFont("dejavusans", 34, bold=True))
        except Exception:
            class _NullFont:
                def render(self_inner, *_a, **_k):
                    return pygame.Surface((1, 1), pygame.SRCALPHA)
            null = _NullFont()
            return null, null

    def _window_size(self, fullscreen):
        """Fixed window: the largest level's natural size, capped to ~92% of
        the desktop (or the full desktop when fullscreen)."""
        pygame = self.pygame
        max_w = max_h = 0
        for src in LEVELS:
            w, h = mazemod.parse(src)["size"]
            max_w, max_h = max(max_w, w), max(max_h, h)
        info = pygame.display.Info()
        if fullscreen and info.current_w > 0:
            return info.current_w, info.current_h
        if info.current_w > 0 and info.current_h > 0:
            return (min(max_w, int(info.current_w * 0.92)),
                    min(max_h, int(info.current_h * 0.92)))
        return max_w, max_h  # headless / unknown desktop size

    # -- level handling -----------------------------------------------------
    def _load_level(self, idx):
        self.maze = mazemod.parse(LEVELS[idx])
        self.canvas = self.pygame.Surface(self.maze["size"]).convert()
        self.pos = self.maze["start"].astype(float).copy()
        self.vel = np.zeros(2)

    def _reset_ball(self):
        self.pos = self.maze["start"].astype(float).copy()
        self.vel = np.zeros(2)

    # -- main loop ----------------------------------------------------------
    def run(self, max_frames=None):
        pygame = self.pygame
        frames = 0
        running = True
        while running:
            dt = self.clock.tick(config.FPS) / 1000.0
            dt = min(dt, 0.1)  # avoid spiral-of-death after a stall

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN:
                    running = self._on_key(event.key)

            # Sim reader needs the current key state each frame.
            if hasattr(self.reader, "update"):
                self.reader.update(pygame.key.get_pressed())

            self._update(dt)
            self._draw()
            pygame.display.flip()

            frames += 1
            if max_frames is not None and frames >= max_frames:
                running = False

        self.reader.stop()
        pygame.quit()

    def _on_key(self, key):
        pygame = self.pygame
        if key == pygame.K_ESCAPE:
            return False
        if key == pygame.K_r:                       # recalibrate anytime
            self.reader.calibrate()
            self._cal_started = True
            self.state = CALIBRATE
        elif key == pygame.K_SPACE:
            if self.state == CALIBRATE and self.reader.connected \
                    and not self.reader.calibrating and not self._cal_started:
                self.reader.calibrate()
                self._cal_started = True
            elif self.state == WON:
                self.level_idx = (self.level_idx + 1) % len(LEVELS)
                self._load_level(self.level_idx)
                self._begin_play()
        return True

    def _begin_play(self):
        self._reset_ball()
        self._falls = 0
        self._t0 = time.monotonic()
        self.state = PLAYING

    # -- update -------------------------------------------------------------
    def _update(self, dt):
        if self.state == CALIBRATE:
            if self._cal_started and self.reader.connected \
                    and not self.reader.calibrating:
                self._cal_started = False
                self._begin_play()
            return

        if self.state == FALLEN:
            if time.monotonic() - self._fall_at >= config.FALL_FREEZE:
                self._reset_ball()
                self.state = PLAYING
            return

        if self.state == WON:
            return

        # PLAYING
        if not self.reader.connected:
            return  # pause physics while the link is down

        tilt = self.reader.tilt()
        self._accum += dt
        walls = self.maze["walls"]
        while self._accum >= config.PHYS_DT:
            self.pos, self.vel = physics.step(
                self.pos, self.vel, tilt, config.PHYS_DT, walls)
            self._accum -= config.PHYS_DT

        for hole in self.maze["holes"]:
            if physics.within(self.pos, hole, config.HOLE_R):
                self._falls += 1
                self._fall_at = time.monotonic()
                self.state = FALLEN
                return
        if physics.within(self.pos, self.maze["goal"], config.GOAL_R):
            self._win_time = time.monotonic() - self._t0
            self.state = WON

    # -- rendering ----------------------------------------------------------
    def _draw(self):
        pygame = self.pygame
        s = self.canvas
        s.fill(config.C_BG)

        # floor panel
        w, h = self.maze["size"]
        pygame.draw.rect(s, config.C_FLOOR,
                         (config.MARGIN, config.MARGIN,
                          w - 2 * config.MARGIN, h - 2 * config.MARGIN))

        for hole in self.maze["holes"]:
            pygame.draw.circle(s, config.C_HOLE,
                               (int(hole[0]), int(hole[1])), config.HOLE_R)

        self._draw_goal()

        for (l, t, r, b) in self.maze["walls"]:
            pygame.draw.rect(s, config.C_WALL, (l, t, r - l, b - t))
            pygame.draw.rect(s, config.C_WALL_HI, (l, t, r - l, b - t), 1)

        if self.state != CALIBRATE:
            self._draw_ball()

        self._draw_hud()
        if self.state == CALIBRATE:
            self._overlay_calibrate()
        elif self.state == WON:
            self._overlay_won()

        self._present()

    def _present(self):
        """Scale the natural-size canvas to fit the fixed window, centered
        (letterboxed), preserving aspect ratio."""
        pygame = self.pygame
        cw, ch = self.canvas.get_size()
        sw, sh = self.screen.get_size()
        scale = min(sw / cw, sh / ch)
        tw, th = max(1, int(cw * scale)), max(1, int(ch * scale))
        scaled = pygame.transform.smoothscale(self.canvas, (tw, th))
        self.screen.fill(config.C_BG)
        self.screen.blit(scaled, ((sw - tw) // 2, (sh - th) // 2))

    def _draw_goal(self):
        pygame = self.pygame
        g = self.maze["goal"]
        pulse = 2.0 + 2.0 * abs(np.sin(time.monotonic() * 3.0))
        pygame.draw.circle(s := self.canvas, config.C_GOAL,
                           (int(g[0]), int(g[1])),
                           int(config.GOAL_R + pulse), 3)
        pygame.draw.circle(s, config.C_GOAL,
                           (int(g[0]), int(g[1])), 5)

    def _draw_ball(self):
        pygame = self.pygame
        x, y = int(self.pos[0]), int(self.pos[1])
        pygame.draw.circle(self.canvas, config.C_BALL, (x, y), config.BALL_R)
        pygame.draw.circle(self.canvas, config.C_BALL_HI,
                           (x - config.BALL_R // 3, y - config.BALL_R // 3),
                           max(2, config.BALL_R // 3))

    def _draw_hud(self):
        pygame = self.pygame
        connected = self.reader.connected
        dot = config.C_OK if connected else config.C_BAD
        pygame.draw.circle(self.canvas, dot, (config.MARGIN // 2 + 2,
                                              config.MARGIN // 2), 6)
        link = "linked" if connected else "reconnecting..."
        if self.state == PLAYING:
            elapsed = time.monotonic() - self._t0
        elif self.state == WON:
            elapsed = self._win_time
        else:
            elapsed = 0.0
        txt = (f"level {self.level_idx + 1}/{len(LEVELS)}   "
               f"{elapsed:5.1f}s   falls {self._falls}   {link}")
        self.canvas.blit(self.font.render(txt, True, config.C_TEXT),
                         (config.MARGIN + 6, 8))

        # tilt indicator (little arrow from HUD-right)
        tx, ty = self.reader.tilt()
        cx = self.maze["size"][0] - config.MARGIN
        cy = config.MARGIN // 2 + 2
        pygame.draw.circle(self.canvas, config.C_DIM, (cx, cy), 10, 1)
        pygame.draw.line(self.canvas, config.C_BALL, (cx, cy),
                         (int(cx + tx * 10), int(cy + ty * 10)), 2)

    def _overlay_calibrate(self):
        if not self.reader.connected:
            msg = f"Connecting to {getattr(self.reader, 'uri', 'sensor')} ..."
            sub = "(waiting for the Cora / iiod)"
        elif self.reader.calibrating:
            msg = "Calibrating - hold the board still"
            sub = ""
        else:
            msg = "Hold the board level, then press SPACE"
            sub = "tilt to roll  .  R recalibrate  .  ESC quit"
        self._center_text(msg, sub)

    def _overlay_won(self):
        self._center_text(f"Solved in {self._win_time:.1f}s!",
                          "SPACE next level  .  R recalibrate  .  ESC quit")

    def _blit_fit(self, text, font, color, cx, cy, maxw):
        """Render text centered at (cx, cy), shrinking it to fit maxw."""
        surf = font.render(text, True, color)
        sw, sh = surf.get_size()
        if sw > maxw > 0:
            scale = maxw / sw
            surf = self.pygame.transform.smoothscale(
                surf, (int(sw * scale), max(1, int(sh * scale))))
        self.canvas.blit(surf, surf.get_rect(center=(cx, cy)))

    def _center_text(self, msg, sub=""):
        pygame = self.pygame
        w, h = self.maze["size"]
        maxw = w - 2 * config.MARGIN
        veil = pygame.Surface((w, h), pygame.SRCALPHA)
        veil.fill((0, 0, 0, 150))
        self.canvas.blit(veil, (0, 0))
        self._blit_fit(msg, self.big, config.C_TEXT, w // 2, h // 2 - 12, maxw)
        if sub:
            self._blit_fit(sub, self.font, config.C_DIM,
                           w // 2, h // 2 + 24, maxw)


def build_reader(args):
    if args.sim:
        from sensor import SimReader
        return SimReader().start()
    from sensor import TiltReader
    return TiltReader(uri=args.uri, fs=args.fs, buf=args.buf).start()


def main(argv=None):
    p = argparse.ArgumentParser(description="Tilt maze driven by an ADXL355.")
    p.add_argument("--uri", default=config.DEFAULT_URI,
                   help="libiio context, e.g. ip:analog.local or local:")
    p.add_argument("--sim", action="store_true",
                   help="no hardware; drive with arrow keys / WASD")
    p.add_argument("--fs", type=int, default=config.SAMPLE_RATE)
    p.add_argument("--buf", type=int, default=config.RX_BUFFER)
    p.add_argument("--level", type=int, default=0)
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--selftest-frames", type=int, default=None,
                   help="run N frames headless (SDL dummy) then exit")
    args = p.parse_args(argv)

    if args.selftest_frames is not None:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
        args.sim = True

    reader = build_reader(args)
    game = Game(reader, fullscreen=args.fullscreen, start_level=args.level)
    if args.selftest_frames is not None:
        game._begin_play()  # skip the SPACE gate so physics runs headless
    game.run(max_frames=args.selftest_frames)
    return 0


if __name__ == "__main__":
    sys.exit(main())
