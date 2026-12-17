"""Flat dark and light palettes shared by the main window and dialogs."""

BG = "#222222"
HEADER_BG = "#1d1d1d"
TOOLBAR_BG = "#303030"
ROW_BG = "#252525"
ROW_ODD = "#292929"
HOVER_BG = "#3d3d3d"
FG = "#eeeeee"
MUTED = "#aaaaaa"
DISABLED_FG = "#666666"
ACCENT = "#69c977"
EDGE = "#454545"
BLUE = "#4a9ad6"
SELECTED = "#2f6fb5"

DARK_THEME = {
    "BG": BG, "HEADER_BG": HEADER_BG, "TOOLBAR_BG": TOOLBAR_BG,
    "ROW_BG": ROW_BG, "ROW_ODD": ROW_ODD, "HOVER_BG": HOVER_BG,
    "EDGE": EDGE, "FG": FG, "MUTED": MUTED, "DISABLED_FG": DISABLED_FG,
    "ACCENT": ACCENT, "BLUE": BLUE, "SELECTED": SELECTED,
    "ICON_COLORS": {
        "add": "#69c977", "resume": "#4a9ad6", "stop": "#9ca4af",
        "stop_all": "#9ca4af", "delete": "#dc6b72", "clear_done": "#dc6b72",
        "options": "#aa91cb", "scheduler": "#d9ac48",
        "start_queue": "#5caacc", "stop_queue": "#5caacc",
        "grabber": "#b896ca", "friend": "#d290ae",
    },
}
LIGHT_THEME = {
    "BG": "#f8f8f8", "HEADER_BG": "#efefef", "ROW_BG": "#ffffff",
    "ROW_ODD": "#f4f5f7", "TOOLBAR_BG": "#e4e4e4",
    "HOVER_BG": "#d8d8d8", "EDGE": "#cfcfcf", "FG": "#1e1e1e",
    "MUTED": "#5e5e5e", "DISABLED_FG": "#a3a3a3",
    "ACCENT": "#2e8b57", "BLUE": "#2374b8", "SELECTED": "#2b74c7",
    "ICON_COLORS": {
        "add": "#2e8b57", "resume": "#2374b8", "stop": "#636b75",
        "stop_all": "#636b75", "delete": "#c4454d", "clear_done": "#c4454d",
        "options": "#7a5ca3", "scheduler": "#b5831d",
        "start_queue": "#2f7fa3", "stop_queue": "#2f7fa3",
        "grabber": "#8a5ea3", "friend": "#b85c86",
    },
}
THEMES = {"dark": DARK_THEME, "light": LIGHT_THEME}
ACTIVE_MODE = "dark"


def palette() -> dict:
    """Return the palette for the currently active theme."""
    return THEMES.get(ACTIVE_MODE, DARK_THEME)


def style_dialog(dialog) -> None:
    """Give a Toplevel the same background as the Scheduler window.

    Tk's default widget palette can differ from the ``clam`` ttk theme used by
    the main window, especially in light mode.  Setting the native background
    explicitly keeps Options, Grabber and every other popup visually identical
    to the Scheduler reference window.
    """
    colors = palette()
    dialog.configure(bg=colors["BG"])
