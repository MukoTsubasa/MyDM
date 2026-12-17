"""Tk Canvas fallback for the shared 48x48 dual-tone toolbar glyphs."""

from __future__ import annotations

import math
import tkinter as tk


def draw_toolbar_icon(canvas: tk.Canvas, name: str, color: str,
                      bg_hex: str = "#1d1d1d") -> None:
    """Draw the same ~30px optical footprint as the Pillow glyphs."""
    rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
    # Tk Canvas has no per-shape alpha: blend a subtle tint into the toolbar.
    backdrop = tuple(int(bg_hex[index:index + 2], 16) for index in (1, 3, 5))
    tint = "#" + "".join(f"{round(bg * .84 + ink * .16):02x}"
                       for bg, ink in zip(backdrop, rgb))

    def line(*coords, width=2.4):
        canvas.create_line(*coords, fill=color, width=width,
                           capstyle=tk.ROUND, joinstyle=tk.ROUND,
                           tags=("toolbar-ink",))

    def circle(x0, y0, x1, y1, *, fill="", width=2.4):
        canvas.create_oval(x0, y0, x1, y1, fill=fill, outline=color,
                           width=width, tags=("toolbar-outline",
                                              "toolbar-solid" if fill == color
                                              else "toolbar-tint" if fill == tint else ""))

    def box(x0, y0, x1, y1, *, fill="", width=2.4):
        canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline=color,
                                width=width, tags=("toolbar-outline",
                                                   "toolbar-solid" if fill == color
                                                   else "toolbar-tint" if fill == tint else ""))

    def poly(*coords, fill=tint, width=2.4):
        canvas.create_polygon(*coords, fill=fill, outline=color, width=width,
                              joinstyle=tk.ROUND,
                              tags=("toolbar-outline",
                                    "toolbar-solid" if fill == color else "toolbar-tint"))

    if name == "add":
        circle(9, 9, 39, 39, fill=tint)
        line(24, 16, 24, 32, width=2.8)
        line(16, 24, 32, 24, width=2.8)
    elif name == "resume":
        circle(9, 9, 39, 39, fill=tint)
        poly(20.5, 17, 31.5, 24, 20.5, 31, fill=color, width=2.2)
    elif name == "stop":
        circle(9, 9, 39, 39, fill=tint)
        box(18.5, 18.5, 29.5, 29.5, fill=color, width=2)
    elif name == "stop_all":
        poly(18, 25, 18, 12.5, 21.6, 12.5, 21.6, 23,
             21.6, 10.5, 25.2, 10.5, 25.2, 22,
             25.2, 12, 28.8, 12, 28.8, 24,
             32.5, 21.8, 34.5, 24.3, 29, 37,
             19, 37, 12.2, 27.5, 14.8, 25.1, width=2.3)
    elif name in ("delete", "clear_done"):
        line(13, 15, 35, 15)
        line(19.5, 15, 19.5, 11.5, 28.5, 11.5, 28.5, 15)
        poly(16, 15, 32, 15, 30.2, 38, 17.8, 38)
        if name == "delete":
            line(21.5, 20.5, 21.5, 32.5)
            line(26.5, 20.5, 26.5, 32.5)
        else:
            line(19.5, 26.5, 23, 30, 29.5, 22, width=2.6)
    elif name == "options":
        for degrees in range(0, 360, 45):
            angle = math.radians(degrees)
            line(24 + 12.5 * math.cos(angle), 24 + 12.5 * math.sin(angle),
                 24 + 16 * math.cos(angle), 24 + 16 * math.sin(angle), width=3.2)
        circle(12, 12, 36, 36, fill=tint)
        circle(19.2, 19.2, 28.8, 28.8, fill=bg_hex)
    elif name == "scheduler":
        circle(10.5, 11.5, 37.5, 38.5, fill=tint)
        line(24, 17, 24, 25, 29.5, 28.5)
        line(9.5, 14.5, 13.5, 10.2, 17.5, 9)
        line(38.5, 14.5, 34.5, 10.2, 30.5, 9)
    elif name in ("start_queue", "stop_queue"):
        box(10.5, 10.5, 31.5, 30.5, fill=tint)
        box(16.5, 16.5, 37.5, 36.5, fill=tint)
        if name == "start_queue":
            poly(23.5, 21.5, 31.5, 26.5, 23.5, 31.5, fill=color, width=2)
        else:
            box(22.5, 22.5, 31.5, 31.5, fill=color, width=2)
    elif name == "grabber":
        circle(9, 9, 35, 35, fill=tint)
        canvas.create_oval(16, 9, 28, 35, outline=color, width=2,
                           tags=("toolbar-outline",))
        line(9, 22, 35, 22, width=2)
        line(31.5, 31.5, 39.5, 39.5, width=3.2)
    elif name == "friend":
        canvas.create_oval(10.7, 12.7, 24.3, 26.3,
                           fill=tint, outline="", tags=("toolbar-outline",))
        canvas.create_oval(23.7, 12.7, 37.3, 26.3,
                           fill=tint, outline="", tags=("toolbar-outline",))
        poly(11.4, 22.5, 36.6, 22.5, 24, 37.5)
        line(11.5, 22.8, 24, 37.5, 36.5, 22.8)
