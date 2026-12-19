"""Allow launching peyk with `python3 -m src` (or `python3 -m peyk` when installed)."""

from __future__ import annotations

import sys

from .app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
