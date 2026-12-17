"""Generate the extension PNG icons using only the standard library."""

import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(HERE, "icons")


def chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def make_icon(size: int) -> bytes:
    rows = []
    for y in range(size):
        row = bytearray([0])  # PNG filter: none
        for x in range(size):
            nx, ny = (x + 0.5) / size, (y + 0.5) / size
            # Rounded-square blue badge.
            edge = 0.06
            inside = (edge < nx < 1 - edge) and (edge < ny < 1 - edge)
            # Round the four corners.
            cx = min(nx, 1 - nx) - edge
            cy = min(ny, 1 - ny) - edge
            if cx < 0 and cy < 0 and (cx * cx + cy * cy) > edge * edge:
                inside = False
            if not inside:
                row.extend((0, 0, 0, 0))
                continue

            # White download arrow: vertical shaft + downward triangle.
            shaft = 0.40 < nx < 0.60 and 0.24 < ny < 0.60
            tri = (0.60 <= ny < 0.78 and
                   abs(nx - 0.5) < (0.78 - ny) * 1.15)
            if shaft or tri:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((37, 99, 235, 255))  # #2563eb
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # RGBA, 8-bit
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(raw, 9)) +
            chunk(b"IEND", b""))


def main() -> None:
    os.makedirs(ICON_DIR, exist_ok=True)
    for size in (16, 32, 48, 128):
        path = os.path.join(ICON_DIR, f"icon{size}.png")
        with open(path, "wb") as fh:
            fh.write(make_icon(size))
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
