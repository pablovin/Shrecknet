"""Fog on a battle map (Documentation/Architecture/PLAY_TABLE.md, "Fog").

A coarse raster lies over the scene. It is stored and sent as run lengths, row after row, beginning with an open run, so
`[10, 4, 6]` is ten open cells, four covered and six open.
"""
from __future__ import annotations

from collections.abc import Sequence
from math import ceil, floor

from app.models.play_table import PlayScene, PlayToken

# Along the longer side: fine enough for a round brush, and small enough to send with every change.
CELLS = 240


class Fog:
    def __init__(self, width: int, height: int, runs: Sequence[int] | None = None):
        self.cell = max(width, height) / CELLS
        self.columns, self.rows = max(1, ceil(width / self.cell - 1e-6)), max(1, ceil(height / self.cell - 1e-6))
        self.cells = bytearray(self.columns * self.rows)
        at, covered = 0, False
        for run in runs or ():
            if covered:
                self.cells[at:at + run] = b"\1" * len(self.cells[at:at + run])
            at, covered = at + run, not covered

    def runs(self) -> list[int] | None:
        """None when nothing is covered."""
        if not any(self.cells):
            return None
        found, at, looking_for = [], 0, 1
        while at < len(self.cells):
            end = self.cells.find(looking_for, at)
            end = len(self.cells) if end < 0 else end
            found.append(end - at)
            at, looking_for = end, 1 - looking_for
        return found

    def covers(self, x: float, y: float) -> bool:
        column = min(self.columns - 1, max(0, floor(x / self.cell)))
        row = min(self.rows - 1, max(0, floor(y / self.cell)))
        return bool(self.cells[row * self.columns + column])

    def fill(self, covered: bool) -> None:
        self.cells[:] = (b"\1" if covered else b"\0") * len(self.cells)

    def paint(self, points: Sequence[tuple[float, float]], radius: float, covered: bool) -> None:
        """A stroke of a round brush through these points."""
        value, reach = int(covered), max(radius / self.cell, .5)
        places = [(x / self.cell, y / self.cell) for x, y in points]
        for (ax, ay), (bx, by) in zip(places, places[1:] or places):
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            for row in range(max(0, floor(min(ay, by) - reach)), min(self.rows, ceil(max(ay, by) + reach) + 1)):
                for column in range(max(0, floor(min(ax, bx) - reach)), min(self.columns, ceil(max(ax, bx) + reach) + 1)):
                    px, py = column + .5 - ax, row + .5 - ay
                    along = min(1, max(0, (px * dx + py * dy) / length)) if length else 0
                    if (px - along * dx) ** 2 + (py - along * dy) ** 2 <= reach * reach:
                        self.cells[row * self.columns + column] = value


def fog_of(scene: PlayScene) -> Fog:
    return Fog(scene.width, scene.height, scene.fog)


def open_to_players(token: PlayToken, fog: Fog) -> bool:
    """A player's own piece is always on the table; the Game Master's can be hidden or stand in the fog."""
    return token.user_id is not None or not (token.hidden or fog.covers(token.x, token.y))
