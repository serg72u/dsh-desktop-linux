#!/usr/bin/env python3
"""Render assets/icon.svg into the PNG sizes used by the app and installers."""
import os
import sys

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "assets", "icon.svg")
OUT = os.path.join(HERE, "..", "assets", "icons")
SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    for size in SIZES:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(SRC, size, size, True)
        path = os.path.join(OUT, f"dsh-desktop-{size}.png")
        pixbuf.savev(path, "png", [], [])
        print("wrote", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
