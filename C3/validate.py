"""Thin wrapper that reuses C2/validate.py so C3 stays in sync with C1 and C2."""

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from C2 import validate as c2_validate


def validate(topology_path=c2_validate.DEFAULT_TOPOLOGY):
    return c2_validate.validate(topology_path)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else c2_validate.DEFAULT_TOPOLOGY
    try:
        ok = validate(path)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if ok else 1)
