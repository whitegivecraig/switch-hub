# -*- coding: utf-8 -*-
"""Top-level CLI launcher for SwitchHub."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from switch_hub.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
