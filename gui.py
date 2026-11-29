# -*- coding: utf-8 -*-
"""Top-level GUI launcher for SwitchHub (packaged as gui.exe)."""

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from switch_hub.gui_app import main

if __name__ == "__main__":
    raise SystemExit(main())
