# MyDM UI & Icon Refinement Implementation Guide (Python / Tkinter)

This guide translates the visual refinements approved in `mydm_original_preview.html` into concrete, **UI-only** Python changes across your `app/` package. No core download engine (`core/`) logic, IPC protocols, or configuration schemas are altered.

---

## Summary of Visual Changes

1. **Cohesive Dual-Tone Toolbar Icons (`app/pillow_icons.py` & `app/toolbar_icons.py`)**:
   * Standardizes all 12 toolbar icons onto an identical optical bounding box (`x: 9–39`, `y: 9–39` on a `48×48` logical grid, matching a `30×30` visual footprint).
   * Fixes the proportion mismatch on **Delete** and **Delete C...**, aligning the trash-can lid, body, and internal glyphs with the circular and stacked-card icons.
   * Adds subtle `14%–18%` alpha translucent fills (`RGBA`) behind crisp `2.4px` rounded strokes when rendered via Pillow (`4×` supersampled), with a matching vector fallback in `app/toolbar_icons.py`.

2. **Unified Flat Dark & White Themes (`app/theme.py` & `app/main.py`)**:
   * Eliminates mismatched surfaces (`#1a2633`, `#383838`, `#444444`, `#333`) and unstyled `ttk.Scrollbar` troughs/arrows.
   * Standardizes every window, dialog, input field, hover state, menu, and scrollbar onto a strict 5-tone flat hierarchy in both **Dark** and **White (Light)** modes:
     * **Chrome / Titlebar / Menubar / Toolbar / Status Bar:** `#1d1d1d` (Dark) / `#efefef` (White)
     * **Primary Window & Dialog Canvas:** `#222222` (Dark) / `#f8f8f8` (White)
     * **Sidebar, Treeview Rows & Input Fields:** `#252525` / `#292929` (Dark) · `#ffffff` / `#f4f5f7` (White)
     * **Headers, Buttons, Menus & Scrollbar Thumbs:** `#303030` → `#3d3d3d` hover (Dark) · `#e4e4e4` → `#d8d8d8` hover (White)
     * **1px Structural Borders & Dividers:** `#454545` (Dark) / `#cfcfcf` (White)

---

## 1. Unified Dark & White Palettes (`app/theme.py`)

Update `app/theme.py` so every module imports from a unified theme dictionary (while keeping module-level default constants for backward compatibility):

```python
"""Unified flat Dark and White (Light) theme constants for MyDM."""

DARK_THEME = {
    "BG": "#222222",           # Primary window and dialog background
    "HEADER_BG": "#1d1d1d",    # Titlebar, menubar, toolbar, status bar, scrollbar track
    "ROW_BG": "#252525",       # Sidebar, list rows, read-only/input field surfaces
    "ROW_ODD": "#292929",      # Alternating table row background
    "TOOLBAR_BG": "#303030",   # Table headings, flat buttons, menus, scrollbar thumbs
    "HOVER_BG": "#3d3d3d",     # Unified hover state for buttons, menus, headings, thumbs
    "EDGE": "#454545",         # 1px structural borders and separators
    "FG": "#eeeeee",           # Primary text
    "MUTED": "#aaaaaa",        # Secondary labels and metadata
    "DISABLED_FG": "#666666",  # Disabled toolbar icons and inactive text
    "ACCENT": "#69c977",       # Completed segment / success indicator
    "BLUE": "#4a9ad6",         # Primary action button and active progress fill
    "SELECTED": "#2f6fb5",     # Active Treeview row selection
    "ICON_COLORS": {
        "add": "#69c977",
        "resume": "#4a9ad6",
        "stop": "#9ca4af",
        "stop_all": "#9ca4af",
        "delete": "#dc6b72",
        "clear_done": "#dc6b72",
        "options": "#aa91cb",
        "scheduler": "#d9ac48",
        "start_queue": "#5caacc",
        "stop_queue": "#5caacc",
        "grabber": "#b896ca",
        "friend": "#d290ae",
    },
}

LIGHT_THEME = {
    "BG": "#f8f8f8",           # Primary window and dialog background
    "HEADER_BG": "#efefef",    # Titlebar, menubar, toolbar, status bar, scrollbar track
    "ROW_BG": "#ffffff",       # Sidebar, list rows, read-only/input field surfaces
    "ROW_ODD": "#f4f5f7",      # Alternating table row background
    "TOOLBAR_BG": "#e4e4e4",   # Table headings, flat buttons, menus, scrollbar thumbs
    "HOVER_BG": "#d8d8d8",     # Unified hover state for buttons, menus, headings, thumbs
    "EDGE": "#cfcfcf",         # 1px structural borders and separators
    "FG": "#1e1e1e",           # Primary text
    "MUTED": "#5e5e5e",        # Secondary labels and metadata
    "DISABLED_FG": "#a3a3a3",  # Disabled toolbar icons and inactive text
    "ACCENT": "#2e8b57",       # Completed segment / success indicator
    "BLUE": "#2374b8",         # Primary action button and active progress fill
    "SELECTED": "#2b74c7",     # Active Treeview row selection
    "ICON_COLORS": {
        "add": "#2e8b57",
        "resume": "#2374b8",
        "stop": "#636b75",
        "stop_all": "#636b75",
        "delete": "#c4454d",
        "clear_done": "#c4454d",
        "options": "#7a5ca3",
        "scheduler": "#b5831d",
        "start_queue": "#2f7fa3",
        "stop_queue": "#2f7fa3",
        "grabber": "#8a5ea3",
        "friend": "#b85c86",
    },
}

THEMES = {"dark": DARK_THEME, "light": LIGHT_THEME}

# Default module-level aliases (Dark Theme)
BG = DARK_THEME["BG"]
HEADER_BG = DARK_THEME["HEADER_BG"]
ROW_BG = DARK_THEME["ROW_BG"]
ROW_ODD = DARK_THEME["ROW_ODD"]
TOOLBAR_BG = DARK_THEME["TOOLBAR_BG"]
HOVER_BG = DARK_THEME["HOVER_BG"]
EDGE = DARK_THEME["EDGE"]
FG = DARK_THEME["FG"]
MUTED = DARK_THEME["MUTED"]
DISABLED_FG = DARK_THEME["DISABLED_FG"]
ACCENT = DARK_THEME["ACCENT"]
BLUE = DARK_THEME["BLUE"]
SELECTED = DARK_THEME["SELECTED"]
```

---

## 2. Optically Balanced Dual-Tone Toolbar Icons (`app/pillow_icons.py`)

Pass `bg_hex: str = "#1d1d1d"` (`HEADER_BG` of the active theme) into `render_toolbar_icon_png(name, color, size, bg_hex)` so the inner cutouts on **Options**, **Start Queue**, and **Stop Queue** blend seamlessly into both the Dark (`#1d1d1d`) and White (`#efefef`) toolbars.

Create or update **`app/pillow_icons.py`**:

```python
"""4x-supersampled dual-tone toolbar icons matching the refined 48x48 grid."""

from __future__ import annotations

import io
import math
from PIL import Image, ImageDraw

SS = 4  # Supersampling factor for crisp anti-aliased edges


def _rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def render_toolbar_icon_png(
    name: str, color: str, size: int, bg_hex: str = "#1d1d1d"
) -> bytes:
    """Render a 48x48 logical icon at `size * SS` and downscale with LANCZOS."""
    canvas_px = size * SS
    scale = canvas_px / 48.0
    img = Image.new("RGBA", (canvas_px, canvas_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")

    ink = _rgba(color, 255)
    tint = _rgba(color, 40)        # ~16% translucent fill
    strong_tint = _rgba(color, 225)
    cutout = _rgba(bg_hex, 255)

    def s(val: float) -> float:
        return val * scale

    def sw(width: float) -> int:
        return max(1, round(width * scale))

    def circle(cx: float, cy: float, r: float, *, fill=None, outline=ink, width=2.4):
        bbox = [s(cx - r), s(cy - r), s(cx + r), s(cy + r)]
        draw.ellipse(bbox, fill=fill, outline=outline, width=sw(width))

    def line(pts: list[tuple[float, float]], *, fill=ink, width=2.4):
        scaled = [(s(x), s(y)) for x, y in pts]
        w = sw(width)
        draw.line(scaled, fill=fill, width=w, joint="curve")
        r = w / 2.0
        for px, py in (scaled[0], scaled[-1]):
            draw.ellipse([px - r, py - r, px + r, py + r], fill=fill)

    def poly(pts: list[tuple[float, float]], *, fill=None, outline=ink, width=2.4):
        scaled = [(s(x), s(y)) for x, y in pts]
        if fill:
            draw.polygon(scaled, fill=fill)
        if outline:
            line(pts + [pts[0]], fill=outline, width=width)

    def rect(x0: float, y0: float, x1: float, y1: float, *,
             fill=None, outline=ink, width=2.4, radius: float = 0.0):
        bbox = [s(x0), s(y0), s(x1), s(y1)]
        if radius > 0:
            draw.rounded_rectangle(bbox, radius=s(radius), fill=fill,
                                   outline=outline, width=sw(width))
        else:
            draw.rectangle(bbox, fill=fill, outline=outline, width=sw(width))

    # --- Uniform 48x48 Optical Geometry (bounds ~9..39) ---
    if name == "add":
        circle(24, 24, 15, fill=tint, width=2.4)
        line([(24, 16), (24, 32)], width=2.8)
        line([(16, 24), (32, 24)], width=2.8)

    elif name == "resume":
        circle(24, 24, 15, fill=tint, width=2.4)
        poly([(20.5, 17), (31.5, 24), (20.5, 31)], fill=strong_tint, width=2.2)

    elif name == "stop":
        circle(24, 24, 15, fill=tint, width=2.4)
        rect(18.5, 18.5, 29.5, 29.5, fill=strong_tint, width=2.0, radius=1.5)

    elif name == "stop_all":
        hand = [
            (18, 25), (18, 12.5), (21.6, 12.5), (21.6, 23),
            (21.6, 10.5), (25.2, 10.5), (25.2, 22),
            (25.2, 12), (28.8, 12), (28.8, 24),
            (32.5, 21.8), (34.5, 24.3), (29, 37),
            (19, 37), (12.2, 27.5), (14.8, 25.1),
        ]
        poly(hand, fill=tint, width=2.3)

    elif name in ("delete", "clear_done"):
        line([(13, 15), (35, 15)], width=2.4)
        line([(19.5, 15), (19.5, 11.5), (28.5, 11.5), (28.5, 15)], width=2.4)
        poly([(16, 15), (32, 15), (30.2, 38), (17.8, 38)], fill=tint, width=2.4)
        if name == "delete":
            line([(21.5, 20.5), (21.5, 32.5)], width=2.4)
            line([(26.5, 20.5), (26.5, 32.5)], width=2.4)
        else:
            line([(19.5, 26.5), (23, 30), (29.5, 22)], width=2.6)

    elif name == "options":
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            line([
                (24 + 12.5 * math.cos(rad), 24 + 12.5 * math.sin(rad)),
                (24 + 16.0 * math.cos(rad), 24 + 16.0 * math.sin(rad)),
            ], width=3.2)
        circle(24, 24, 12, fill=tint, width=2.4)
        circle(24, 24, 4.8, fill=cutout, width=2.4)

    elif name == "scheduler":
        circle(24, 25, 13.5, fill=tint, width=2.4)
        line([(24, 17), (24, 25), (29.5, 28.5)], width=2.5)
        line([(9.5, 14.5), (13.5, 10.2), (17.5, 9)], width=2.5)
        line([(38.5, 14.5), (34.5, 10.2), (30.5, 9)], width=2.5)

    elif name == "start_queue":
        rect(10.5, 10.5, 31.5, 30.5, fill=tint, width=2.4, radius=2.0)
        rect(16.5, 16.5, 37.5, 36.5, fill=cutout, outline=None)
        rect(16.5, 16.5, 37.5, 36.5, fill=tint, width=2.4, radius=2.0)
        poly([(23.5, 21.5), (31.5, 26.5), (23.5, 31.5)], fill=strong_tint, width=2.0)

    elif name == "stop_queue":
        rect(10.5, 10.5, 31.5, 30.5, fill=tint, width=2.4, radius=2.0)
        rect(16.5, 16.5, 37.5, 36.5, fill=cutout, outline=None)
        rect(16.5, 16.5, 37.5, 36.5, fill=tint, width=2.4, radius=2.0)
        rect(22.5, 22.5, 31.5, 31.5, fill=strong_tint, width=2.0, radius=1.0)

    elif name == "grabber":
        circle(22, 22, 13, fill=tint, width=2.4)
        draw.ellipse([s(16), s(9), s(28), s(35)], outline=ink, width=sw(2.0))
        line([(9, 22), (35, 22)], width=2.0)
        line([(31.5, 31.5), (39.5, 39.5)], width=3.2)

    elif name == "friend":
        circle(17.5, 19.5, 6.8, fill=tint, outline=None)
        circle(30.5, 19.5, 6.8, fill=tint, outline=None)
        poly([(11.4, 22.5), (36.6, 22.5), (24, 37.5)], fill=tint, outline=None)
        draw.arc([s(10.7), s(12.7), s(24.3), s(26.3)], start=155, end=355,
                 fill=ink, width=sw(2.4))
        draw.arc([s(23.7), s(12.7), s(37.3), s(26.3)], start=185, end=25,
                 fill=ink, width=sw(2.4))
        line([(11.5, 22.8), (24, 37.5), (36.5, 22.8)], width=2.4)

    final_img = img.resize((size, size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final_img.save(buf, format="PNG")
    return buf.getvalue()
```

### Updating the Canvas Fallback (`app/toolbar_icons.py`)

Pass `bg_hex: str = "#1d1d1d"` into `draw_toolbar_icon(canvas, name, color, bg_hex="#1d1d1d")` so the fallback canvas shapes (`options`, `start_queue`, `stop_queue`) also match the active theme's toolbar surface:

```python
    if name == "add":
        circle(9, 9, 39, 39)
        line(24, 16, 24, 32, width=2.8)
        line(16, 24, 32, 24, width=2.8)
    elif name == "resume":
        circle(9, 9, 39, 39)
        canvas.create_polygon(20.5, 17, 31.5, 24, 20.5, 31,
                              fill=color, outline=color, width=2,
                              tags=("toolbar-ink", "toolbar-outline"))
    elif name == "stop":
        circle(9, 9, 39, 39)
        canvas.create_rectangle(18.5, 18.5, 29.5, 29.5,
                                fill=color, outline=color, width=2,
                                tags=("toolbar-ink", "toolbar-outline"))
    elif name in ("delete", "clear_done"):
        line(13, 15, 35, 15)
        line(19.5, 15, 19.5, 11.5, 28.5, 11.5, 28.5, 15)
        line(16, 15, 17.8, 38, 30.2, 38, 32, 15)
        if name == "delete":
            line(21.5, 20.5, 21.5, 32.5)
            line(26.5, 20.5, 26.5, 32.5)
        else:
            line(19.5, 26.5, 23, 30, 29.5, 22, width=2.6)
```

---

## 3. Applying Theme Switching, Flat Scrollbars & Dividers (`app/main.py`)

### A. Active Theme Lookup Helper (`App._t`)

Add a small helper on `App` (and pass `theme: dict` into dialogs) that reads `self.theme_mode` (`"dark"` or `"light"`, persisted in `settings["theme"]`):

```python
from app.theme import THEMES

class App(tk.Tk):
    def _t(self, key: str):
        return THEMES[self.theme_mode][key]
```

When switching between `"dark"` and `"light"` (via **View → Theme → Dark / White** or a toolbar/menu toggle):
1. Update `self.theme_mode` and save it to your UI settings.
2. Re-run `self._style()` so all `ttk` widgets (`Treeview`, `TScrollbar`, `TButton`, `TEntry`, `TCombobox`) immediately adopt the new palette.
3. Update `tk.Frame`, `tk.Label`, `tk.Canvas`, and `tk.Menu` backgrounds (`HEADER_BG`, `BG`, `ROW_BG`, `TOOLBAR_BG`) and regenerate the toolbar PNGs passing `bg_hex=self._t("HEADER_BG")` and `color=self._t("ICON_COLORS")[glyph]`.

### B. Flat `ttk.Style` Rules for Both Themes (`App._style`)

In `App._style()`, configure `TScrollbar`, `TEntry`, `TCombobox`, `TButton`, and `Treeview` using `t = THEMES[self.theme_mode]` so Windows `clam` theme draws completely flat scrollbars and controls in both Dark and White modes:

```python
        t = THEMES[self.theme_mode]

        style.configure("TButton", background=t["TOOLBAR_BG"], foreground=t["FG"],
                        bordercolor=t["EDGE"], lightcolor=t["TOOLBAR_BG"],
                        darkcolor=t["TOOLBAR_BG"], relief="flat", padding=(8, 5))
        style.map("TButton",
                  background=[("disabled", t["HEADER_BG"]), ("pressed", t["SELECTED"]),
                              ("active", t["HOVER_BG"])],
                  foreground=[("disabled", t["DISABLED_FG"]), ("active", t["FG"])])

        style.configure("TEntry", fieldbackground=t["ROW_BG"], foreground=t["FG"],
                        insertcolor=t["FG"], bordercolor=t["EDGE"], lightcolor=t["EDGE"],
                        darkcolor=t["EDGE"], padding=5)
        style.map("TEntry",
                  fieldbackground=[("readonly", t["ROW_BG"]), ("disabled", t["HEADER_BG"])],
                  bordercolor=[("focus", t["BLUE"])])

        style.configure("TCombobox", fieldbackground=t["ROW_BG"],
                        background=t["TOOLBAR_BG"], foreground=t["FG"], arrowcolor=t["FG"],
                        bordercolor=t["EDGE"], lightcolor=t["TOOLBAR_BG"],
                        darkcolor=t["TOOLBAR_BG"], padding=4)
        style.map("TCombobox",
                  fieldbackground=[("readonly", t["ROW_BG"])],
                  background=[("active", t["HOVER_BG"])],
                  foreground=[("readonly", t["FG"])])

        style.configure("Treeview", background=t["ROW_BG"], fieldbackground=t["ROW_BG"],
                        foreground=t["FG"], rowheight=self._px(17), borderwidth=0,
                        font="TkDefaultFont")
        style.configure("Treeview.Heading", background=t["TOOLBAR_BG"], foreground=t["FG"],
                        relief="flat", borderwidth=0, padding=(6, 6),
                        font="MyDMBoldFont")
        style.map("Treeview.Heading", background=[("active", t["HOVER_BG"])])
        style.map("Treeview", background=[("selected", t["SELECTED"])],
                  foreground=[("selected", "#ffffff")])

        # Flat scrollbars (removes 3D trough/thumb highlights in both themes)
        style.configure("TScrollbar",
                        background=t["TOOLBAR_BG"],
                        troughcolor=t["HEADER_BG"],
                        bordercolor=t["HEADER_BG"],
                        lightcolor=t["TOOLBAR_BG"],
                        darkcolor=t["TOOLBAR_BG"],
                        arrowcolor=t["MUTED"],
                        gripcount=0,
                        relief="flat",
                        borderwidth=0)
        style.map("TScrollbar",
                  background=[("active", t["EDGE"]), ("pressed", t["HOVER_BG"])],
                  arrowcolor=[("active", t["FG"]), ("disabled", t["DISABLED_FG"])])
```

### C. Subtle 1px Pane Dividers Between Pinned & Center Columns (`App._build_ui`)

In `_build_ui()`, give `columns_frame` a `t["BG"]` background and add a `1px` `padx=(1, 1)` gap around `self.tree` so the pinned **File Name** pane, horizontally scrollable center pane, and pinned **Description** pane have clean `1px` vertical dividers matching the header separators in both Dark and White themes:

```python
        columns_frame = tk.Frame(right, bg=t["BG"])
        columns_frame.pack(fill="both", expand=True)
        # ...
        self.name_tree.grid(row=0, column=0, sticky="nsew")
        self.tree.grid(row=0, column=1, sticky="nsew", padx=(1, 1))
        self.desc_tree.grid(row=0, column=2, sticky="nsew")
        vsb.grid(row=0, column=3, sticky="ns")
        hsb.grid(row=1, column=1, sticky="ew", padx=(1, 1))
```