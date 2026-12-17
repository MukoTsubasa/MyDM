"""4x-supersampled dual-tone toolbar icons on a shared 48x48 grid."""

from __future__ import annotations

import io
import math

from PIL import Image, ImageColor, ImageDraw

SS = 4


def render_toolbar_icon_png(name: str, color: str, size: int = 30,
                            bg_hex: str = "#1d1d1d") -> bytes:
    """Return a transparent, DPI-scaled PNG with an approximately 30px glyph."""
    size = max(8, int(size))
    scale = size * SS / 48.0
    image = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image, "RGBA")
    rgb = ImageColor.getrgb(color)
    ink = rgb + (255,)
    tint = rgb + (40,)
    solid = rgb + (220,)
    cutout = ImageColor.getrgb(bg_hex) + (255,)

    def s(value):
        return value * scale

    def w(value):
        return max(1, round(value * scale))

    def line(points, *, fill=ink, width=2.4):
        scaled = [(s(x), s(y)) for x, y in points]
        draw.line(scaled, fill=fill, width=w(width), joint="curve")
        radius = w(width) / 2
        for x, y in (scaled[0], scaled[-1]):
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)

    def rect(x0, y0, x1, y1, *, fill=None, outline=ink, width=2.4, radius=0):
        bounds = (s(x0), s(y0), s(x1), s(y1))
        if radius:
            draw.rounded_rectangle(bounds, radius=s(radius), fill=fill,
                                   outline=outline, width=w(width) if outline else 1)
        else:
            draw.rectangle(bounds, fill=fill, outline=outline,
                           width=w(width) if outline else 1)

    def circle(cx, cy, radius, *, fill=None, outline=ink, width=2.4):
        draw.ellipse((s(cx - radius), s(cy - radius),
                      s(cx + radius), s(cy + radius)),
                     fill=fill, outline=outline, width=w(width) if outline else 1)

    def poly(points, *, fill=None, outline=ink, width=2.4):
        if fill:
            draw.polygon([(s(x), s(y)) for x, y in points], fill=fill)
        if outline:
            line(points + [points[0]], fill=outline, width=width)

    if name == "add":
        circle(24, 24, 15, fill=tint)
        line([(24, 16), (24, 32)], width=2.8)
        line([(16, 24), (32, 24)], width=2.8)
    elif name == "resume":
        circle(24, 24, 15, fill=tint)
        poly([(20.5, 17), (31.5, 24), (20.5, 31)], fill=solid, width=2.2)
    elif name == "stop":
        circle(24, 24, 15, fill=tint)
        rect(18.5, 18.5, 29.5, 29.5, fill=solid, width=2, radius=1.5)
    elif name == "stop_all":
        poly([(18, 25), (18, 12.5), (21.6, 12.5), (21.6, 23),
              (21.6, 10.5), (25.2, 10.5), (25.2, 22),
              (25.2, 12), (28.8, 12), (28.8, 24),
              (32.5, 21.8), (34.5, 24.3), (29, 37),
              (19, 37), (12.2, 27.5), (14.8, 25.1)], fill=tint, width=2.3)
    elif name in ("delete", "clear_done"):
        line([(13, 15), (35, 15)])
        line([(19.5, 15), (19.5, 11.5), (28.5, 11.5), (28.5, 15)])
        poly([(16, 15), (32, 15), (30.2, 38), (17.8, 38)], fill=tint)
        if name == "delete":
            line([(21.5, 20.5), (21.5, 32.5)])
            line([(26.5, 20.5), (26.5, 32.5)])
        else:
            line([(19.5, 26.5), (23, 30), (29.5, 22)], width=2.6)
    elif name == "options":
        for degrees in range(0, 360, 45):
            angle = math.radians(degrees)
            line([(24 + 12.5 * math.cos(angle), 24 + 12.5 * math.sin(angle)),
                  (24 + 16 * math.cos(angle), 24 + 16 * math.sin(angle))], width=3.2)
        circle(24, 24, 12, fill=tint)
        circle(24, 24, 4.8, fill=cutout)
    elif name == "scheduler":
        circle(24, 25, 13.5, fill=tint)
        line([(24, 17), (24, 25), (29.5, 28.5)], width=2.5)
        line([(9.5, 14.5), (13.5, 10.2), (17.5, 9)], width=2.5)
        line([(38.5, 14.5), (34.5, 10.2), (30.5, 9)], width=2.5)
    elif name in ("start_queue", "stop_queue"):
        rect(10.5, 10.5, 31.5, 30.5, fill=tint, radius=2)
        rect(16.5, 16.5, 37.5, 36.5, fill=cutout, outline=None)
        rect(16.5, 16.5, 37.5, 36.5, fill=tint, radius=2)
        if name == "start_queue":
            poly([(23.5, 21.5), (31.5, 26.5), (23.5, 31.5)],
                 fill=solid, width=2)
        else:
            rect(22.5, 22.5, 31.5, 31.5, fill=solid, width=2, radius=1)
    elif name == "grabber":
        circle(22, 22, 13, fill=tint)
        draw.ellipse((s(16), s(9), s(28), s(35)), outline=ink, width=w(2))
        line([(9, 22), (35, 22)], width=2)
        line([(31.5, 31.5), (39.5, 39.5)], width=3.2)
    elif name == "friend":
        circle(17.5, 19.5, 6.8, fill=tint, outline=None)
        circle(30.5, 19.5, 6.8, fill=tint, outline=None)
        poly([(11.4, 22.5), (36.6, 22.5), (24, 37.5)], fill=tint, outline=None)
        draw.arc((s(10.7), s(12.7), s(24.3), s(26.3)),
                 start=155, end=355, fill=ink, width=w(2.4))
        draw.arc((s(23.7), s(12.7), s(37.3), s(26.3)),
                 start=185, end=25, fill=ink, width=w(2.4))
        line([(11.5, 22.8), (24, 37.5), (36.5, 22.8)])

    output = io.BytesIO()
    image.resize((size, size), Image.Resampling.LANCZOS).save(output, format="PNG")
    return output.getvalue()
