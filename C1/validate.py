import json
import os
import subprocess
import sys
import tempfile
import yaml

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
YANG_FILE = os.path.join(BASE_DIR, "intent.yang")
YANG_SEARCH_PATH = os.environ.get("YANG_SEARCH_PATH", "/usr/local/share/yang/modules")

def validate_intent(yaml_path: str) -> bool:
    if not os.path.exists(yaml_path):
        print(f"[FAIL] File not found: {yaml_path}")
        return False

    try:
        with open(yaml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        print(f"[FAIL] YAML parse error in {yaml_path}:\n{e}")
        return False

    wrapped = {"intent:teras-hub": data}

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
        json.dump(wrapped, tmp, indent=2)
        tmp_path = tmp.name

    try:
        cmd = ["yanglint"]

        if os.path.isdir(YANG_SEARCH_PATH):
            cmd += ["-p", YANG_SEARCH_PATH]

        cmd += ["-t", "config", YANG_FILE, tmp_path]
        result = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    if result.returncode == 0:
        print(f"[PASS] {yaml_path} is valid.")
        return True
    else:
        print(f"[REJECTED] {yaml_path} failed YANG validation:")
        print(result.stderr.strip())
        return False


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python3 C1/validate.py <path-to-intent.yaml>")
        sys.exit(2)

    ok = validate_intent(sys.argv[1])
    sys.exit(0 if ok else 1)