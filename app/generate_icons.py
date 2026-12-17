"""Generate transparent, antialiased 20px sidebar icons (standard library only)."""

from __future__ import annotations

import math
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(HERE, "icons")
SIZE, SCALE = 16, 4
PALETTE = {
    "folder": "#d9a441", "archive": "#c9a227",
    "documents": "#5b8fd6", "music": "#b45bc9",
    "programs": "#d06262", "video": "#4a9ad6",
    "unfinished": "#c98a3a", "finished": "#4faa6a",
    "grabber": "#8a6bc0", "queues": "#5f8f9f",
    "file": "#8a8f99", "image": "#5aa87a", "audio": "#b45bc9",
}
WHITE = "#f8f8f8"


def _rgb(color: str) -> tuple[int, int, int]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + tag + payload +
            struct.pack(">I", zlib.crc32(tag + payload) & 0xffffffff))


class Drawing:
    def __init__(self, size=SIZE):
        self.size = size
        self.pixels = [bytearray(size * SCALE * 4) for _ in range(size * SCALE)]

    def _paint(self, x: int, y: int, color: str):
        r, g, b = _rgb(color)
        self.pixels[y][4 * x:4 * x + 4] = bytes((r, g, b, 255))

    def polygon(self, points: list[tuple[float, float]], color: str):
        for y in range(self.size * SCALE):
            py = (y + 0.5) * SIZE / (self.size * SCALE)
            for x in range(self.size * SCALE):
                px = (x + 0.5) * SIZE / (self.size * SCALE)
                inside = False
                for i, (x1, y1) in enumerate(points):
                    x2, y2 = points[(i + 1) % len(points)]
                    if (y1 > py) != (y2 > py) and \
                            px < (x2 - x1) * (py - y1) / (y2 - y1) + x1:
                        inside = not inside
                if inside:
                    self._paint(x, y, color)

    def rect(self, x0, y0, x1, y1, color):
        self.polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], color)

    def ellipse(self, cx, cy, rx, ry, color):
        for y in range(self.size * SCALE):
            py = (y + 0.5) * SIZE / (self.size * SCALE)
            for x in range(self.size * SCALE):
                px = (x + 0.5) * SIZE / (self.size * SCALE)
                if ((px - cx) / rx) ** 2 + ((py - cy) / ry) ** 2 <= 1:
                    self._paint(x, y, color)

    def line(self, points: list[tuple[float, float]], color: str, width=1.4):
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            dx, dy = x2 - x1, y2 - y1
            length = dx * dx + dy * dy
            for y in range(self.size * SCALE):
                py = (y + 0.5) * SIZE / (self.size * SCALE)
                for x in range(self.size * SCALE):
                    px = (x + 0.5) * SIZE / (self.size * SCALE)
                    t = max(0, min(1, ((px - x1) * dx + (py - y1) * dy) /
                                   length)) if length else 0
                    if math.hypot(px - x1 - t * dx, py - y1 - t * dy) <= width / 2:
                        self._paint(x, y, color)

    def png(self) -> bytes:
        rows = bytearray()
        for y in range(self.size):
            rows.append(0)
            for x in range(self.size):
                samples = [self.pixels[y * SCALE + j][
                    (x * SCALE + i) * 4:(x * SCALE + i + 1) * 4]
                    for j in range(SCALE) for i in range(SCALE)]
                total_alpha = sum(sample[3] for sample in samples)
                if total_alpha:
                    channels = [sum(sample[k] * sample[3] for sample in samples) //
                                total_alpha for k in range(3)]
                else:
                    channels = [0, 0, 0]
                rows.extend((*channels, total_alpha // (SCALE * SCALE)))
        header = struct.pack(">IIBBBBB", self.size, self.size, 8, 6, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) +
                _chunk(b"IDAT", zlib.compress(rows, 9)) + _chunk(b"IEND", b""))


def make_icon(name: str, size: int = SIZE) -> bytes:
    d = Drawing(size)
    color = PALETTE[name]
    if name in ("folder", "archive", "queues"):
        d.polygon([(2, 5), (7, 5), (9, 7), (18, 7),
                   (18, 16), (2, 16)], color)
        d.line([(3, 9), (17, 9)], WHITE, 1)
        if name == "archive":
            d.rect(9, 8, 11, 15, WHITE)
            for y in (9, 11, 13):
                d.rect(9, y, 10, y + 1, color)
        elif name == "queues":
            d.line([(6, 11), (14, 11)], WHITE, 1)
            d.line([(6, 13), (14, 13)], WHITE, 1)
    elif name in ("file", "documents", "programs"):
        d.polygon([(4, 2), (12, 2), (16, 6), (16, 18), (4, 18)], color)
        d.polygon([(12, 2), (12, 6), (16, 6)], WHITE)
        if name == "documents":
            for y in (9, 12, 15):
                d.line([(6, y), (13, y)], WHITE, 1)
        elif name == "programs":
            d.rect(7, 9, 13, 15, WHITE)
            d.rect(9, 11, 11, 13, color)
    elif name in ("music", "audio"):
        d.line([(10, 4), (16, 2), (16, 13)], color, 2)
        d.line([(10, 4), (10, 15)], color, 2)
        d.ellipse(8, 15, 3.1, 2.2, color)
        d.ellipse(14, 13, 3.1, 2.2, color)
    elif name == "video":
        d.rect(2, 4, 18, 16, color)
        for x in (4, 8, 12, 16):
            d.rect(x, 5, x + 1, 7, WHITE)
            d.rect(x, 13, x + 1, 15, WHITE)
        d.polygon([(8, 7), (8, 13), (13, 10)], WHITE)
    elif name == "image":
        d.rect(2, 3, 18, 17, color)
        d.rect(4, 5, 16, 15, WHITE)
        d.ellipse(12.5, 8, 1.5, 1.5, color)
        d.polygon([(5, 14), (8, 10), (10, 12), (12, 10), (16, 14)], color)
    elif name == "unfinished":
        d.ellipse(10, 10, 8, 8, color)
        d.polygon([(10, 10), (10, 3), (17, 10)], WHITE)
    elif name == "finished":
        d.ellipse(10, 10, 8, 8, color)
        d.line([(5, 10), (9, 14), (15, 7)], WHITE, 2)
    elif name == "grabber":
        d.ellipse(10, 10, 8, 8, color)
        d.line([(2, 10), (18, 10)], WHITE, 1)
        d.line([(10, 2), (10, 18)], WHITE, 1)
        d.ellipse(10, 10, 3, 8, WHITE)
        d.ellipse(10, 10, 2, 7, color)
    return d.png()


def main():
    os.makedirs(ICON_DIR, exist_ok=True)
    for name in PALETTE:
        with open(os.path.join(ICON_DIR, name + ".png"), "wb") as output:
            output.write(make_icon(name))
    print("wrote", len(PALETTE), "icons")


if __name__ == "__main__":
    main()
