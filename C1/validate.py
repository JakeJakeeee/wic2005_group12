import json
import os
import subprocess
import sys
import tempfile
try:
    import yaml
except ImportError:
    print("[ERROR] PyYAML is required.", file=sys.stderr)
    sys.exit(2)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
YANG_FILE = os.path.join(BASE_DIR, "intent.yang")
YANG_SEARCH_PATH = os.environ.get("YANG_SEARCH_PATH", "/usr/local/share/yang/modules")

def validate_intent(yaml_path: str) -> bool:
    try:
        with open(yaml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        print(f"[REJECTED] YAML parse error in {yaml_path}:\n{e}")
        return False

    wrapped = {"intent:teras-hub": data}

    with tempfile.TemporaryDirectory() as directory:
        tmp_path = os.path.join(directory, "intent.json")
        with open(tmp_path, "w", encoding="utf-8") as tmp:
            json.dump(wrapped, tmp, indent=2)

        cmd = ["yanglint"]

        if os.path.isdir(YANG_SEARCH_PATH):
            cmd += ["-p", YANG_SEARCH_PATH]

        cmd += ["-t", "config", YANG_FILE, tmp_path]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise RuntimeError("yanglint was not found on PATH.") from exc

    if result.returncode == 0:
        print(f"[PASS] {yaml_path} is valid.")
        return True

    # Only count a data error. A broken schema or missing module is a tool error.
    if result.returncode < 0 or "Failed to parse input data file" not in result.stderr:
        raise RuntimeError(result.stderr.strip() or f"yanglint exited {result.returncode}")
    print(f"[REJECTED] {yaml_path} failed YANG validation:")
    print(result.stderr.strip())
    return False


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python3 C1/validate.py <path-to-intent.yaml>")
        sys.exit(2)

    try:
        ok = validate_intent(sys.argv[1])
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if ok else 1)
