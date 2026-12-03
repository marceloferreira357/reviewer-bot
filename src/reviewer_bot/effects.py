"""Pure frame functions for the app's animations (no Textual here, so they're
unit-testable): confetti, the review pipeline, sparklines, count-up, shake."""

from __future__ import annotations

import random
from dataclasses import dataclass

# Claude Code's own "working" glyphs.
CLAUDE_SPIN = "·✢✳✶✻✽✻✶✳✢"
CONFETTI = "✦✧✻✶·•*+✳"
SPARK = "▁▂▃▄▅▆▇█"

STAGES = ("checkout", "agents", "merge", "verdict")


RISK_PULSE = ("#E06C5A", "#E8806F", "#F2A898", "#F7C3B7", "#F2A898", "#E8806F")


def meter(ratio: float, frame: int, width: int = 8) -> list[tuple[str, str]]:
    """A budget meter: filled cells, with a glow sliding along the fill.
    Returns (char, kind) cells, kind one of fill · glow · empty."""
    filled = max(0, min(width, round(ratio * width)))
    glow = frame // 2 % (filled + 3) if filled else -1
    return [("▰", "glow" if i == glow else "fill") if i < filled else ("▱", "empty") for i in range(width)]


def reveal(lines: int, frame: int, per_frame: float = 1.5) -> int:
    """How many lines of a screen are visible `frame` frames after it opened."""
    return min(lines, int(frame * per_frame) + 1)


def spin(frame: int, offset: int = 0) -> str:
    return CLAUDE_SPIN[(frame + offset) % len(CLAUDE_SPIN)]


def stage_for(kind: str, text: str, current: str, agents_running: int, agents_total: int) -> str:
    """Advance a review's pipeline from one activity line. Never goes back.
    checkout → agents (any launched) → merge (all returned) → verdict."""
    order = {s: i for i, s in enumerate(STAGES)}
    nxt = current
    if agents_total:
        nxt = "agents" if agents_running else "merge"
    if "writing the verdict" in text.lower():
        nxt = "verdict"
    return nxt if order[nxt] >= order[current] else current


def bar(frame: int, width: int = 12) -> list[tuple[str, bool]]:
    """An indeterminate progress bar: a 4-cell glow travelling left to right.
    Returns (char, lit) cells."""
    pos = frame % (width + 4) - 2
    return [("▰" if abs(i - pos) <= 1 else "▱", abs(i - pos) <= 1) for i in range(width)]


def sparkline(values: list[int]) -> str:
    if not values:
        return ""
    hi = max(values) or 1
    return "".join(SPARK[0] if v == 0 else SPARK[min(len(SPARK) - 1, 1 + (v * (len(SPARK) - 2)) // hi)] for v in values)


def count_up(target: float, frame: int, frames: int = 12) -> float:
    """Ease-out from 0 to target over `frames` frames."""
    if frame >= frames:
        return target
    t = frame / frames
    return target * (1 - (1 - t) ** 3)


def shake(frame: int, frames: int = 8) -> int:
    """Horizontal offset for a short decaying shake."""
    if frame >= frames:
        return 0
    return (2 if frame % 2 == 0 else -2) * (frames - frame) // frames or (1 if frame % 2 == 0 else -1)


@dataclass
class Particle:
    x: float
    y: float
    vy: float
    ch: str
    color: int


class Confetti:
    """Falling confetti inside a w×h box; `frame()` returns rows of (char, color index)."""

    def __init__(self, w: int, h: int, n: int = 38, seed: int | None = None):
        self.w, self.h = w, h
        rnd = random.Random(seed)
        self.parts = [
            Particle(
                rnd.uniform(0, w - 1),
                rnd.uniform(-h, 0),
                rnd.uniform(0.25, 0.7),
                rnd.choice(CONFETTI),
                rnd.randrange(4),
            )
            for _ in range(n)
        ]

    def step(self) -> list[list[tuple[str, int] | None]]:
        grid: list[list[tuple[str, int] | None]] = [[None] * self.w for _ in range(self.h)]
        for p in self.parts:
            p.y += p.vy
            row, col = int(p.y), int(p.x)
            if 0 <= row < self.h and 0 <= col < self.w:
                grid[row][col] = (p.ch, p.color)
        return grid


def spaced(word: str) -> str:
    return " ".join(word)
