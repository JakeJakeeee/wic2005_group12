#!/usr/bin/env python3
"""Rebuild docs/c6/index.html using the saved C6 evidence."""
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.chdir(root)
    from docs.make_operations import build_c6
    build_c6()
