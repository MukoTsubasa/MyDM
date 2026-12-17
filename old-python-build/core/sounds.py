"""Optional notification sounds for download events."""

from __future__ import annotations

import os
import sys


def play(config: dict, event: str) -> bool:
    """Play the configured WAV for ``event``; return False if unavailable."""
    sounds = config.get("sounds") or {}
    path = sounds.get(event) if isinstance(sounds, dict) else None
    if not path or not os.path.isfile(path):
        return False
    if sys.platform == "win32":
        try:
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        except (ImportError, OSError, RuntimeError):
            return False
    return False
