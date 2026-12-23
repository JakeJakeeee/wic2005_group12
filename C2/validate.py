"""
Validate C2's topology together with C1's intent.
"""

import ipaddress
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

INTENT_FILE = "C1/teras.yaml"
INTENT_YANG = "C1/intent.yang"
TOPOLOGY_YANG = "C2/c2-topology.yang"
DEFAULT_TOPOLOGY = "C2/topology.yaml"


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def check_c1():
    """Step 1: reuse C1's validator as-is."""
    result = subprocess.run(
        [sys.executable, "C1/validate.py", INTENT_FILE],
        capture_output=True, text=True,
    )
    output = (result.stdout + result.stderr).strip()
    if result.returncode == 0:
        return True, output
    if result.returncode == 1 and result.stdout.startswith("[REJECTED] "):
        return False, output
    raise RuntimeError(f"C1 validation could not run: {output}")


def check_yang(intent, topology):
    """Step 2: put both files into one JSON document and let yanglint
    check it against both YANG modules, so leafrefs can cross files."""
    data = {
        "intent:teras-hub": intent,         
        "c2-topology:topology": topology,    
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
        json.dump(data, tmp)
        tmp_path = tmp.name
    try:
        result = subprocess.run(
            ["yanglint", "-p", "C1", "-t", "config",
             INTENT_YANG, TOPOLOGY_YANG, tmp_path],
            capture_output=True, text=True,
        )
    finally:
        os.remove(tmp_path)                  # always clean up the temp file
    # Match C1: failed schema loading or a crashed tool is not a data rejection.
    if result.returncode == 0:
        return True, ""
    if result.returncode > 0 and "Failed to parse input data file" in result.stderr:
        return False, result.stderr.strip()
    raise RuntimeError(result.stderr.strip() or f"yanglint exited {result.returncode}")


def check_python(intent, topology):
    """Step 3: rules YANG cannot express. Returns a list of problems."""
    problems = []
    subnets = {t["name"]: ipaddress.ip_network(t["subnet"]) for t in intent["tenant"]}
    subnets6 = {t["name"]: ipaddress.ip_network(t["ipv6-subnet"]) for t in intent["tenant"]}   # each tenant's IPv6 subnet
    underlay = ipaddress.ip_network(topology["underlay"]["network"])

    # Each VTEP IP must sit inside the underlay network.
    for hv in topology["hypervisor"]:
        if ipaddress.ip_address(hv["underlay-ip"]) not in underlay:
            problems.append(f"{hv['name']}: underlay-ip {hv['underlay-ip']} is not in {underlay}")

    # Each endpoint IP must sit inside its own tenant's subnet.
    for ep in topology["endpoint"]:
        net = subnets[ep["tenant"]]
        if ipaddress.ip_address(ep["ip"]) not in net:
            problems.append(f"{ep['name']}: ip {ep['ip']} is not in {ep['tenant']} subnet {net}")
        net6 = subnets6[ep["tenant"]]                                  # this endpoint's tenant IPv6 subnet
        if ipaddress.ip_address(ep["ipv6"]) not in net6:               # IPv6 must sit inside it
            problems.append(f"{ep['name']}: ipv6 {ep['ipv6']} is not in {ep['tenant']} ipv6-subnet {net6}")

    # Every tenant needs at least one endpoint.
    used = {ep["tenant"] for ep in topology["endpoint"]}
    for name in subnets:
        if name not in used:
            problems.append(f"tenant {name} has no endpoint")
    return problems


def validate(topology_path, *, quiet=False):
    ok, out = check_c1()
    if not ok:
        print(f"[REJECTED] C1 intent {INTENT_FILE} is invalid, fix C1 first:")
        print(out.strip())
        return False

    intent = load_yaml(INTENT_FILE)
    try:
        topology = load_yaml(topology_path)
    except yaml.YAMLError as exc:
        print(f"[REJECTED] {topology_path} failed YAML parsing: {exc}")
        return False

    ok, err = check_yang(intent, topology)
    if not ok:
        print(f"[REJECTED] {topology_path} failed YANG validation:")
        print(err)
        return False

    problems = check_python(intent, topology)
    if problems:
        print(f"[REJECTED] {topology_path} failed address checks:")
        for p in problems:
            print(f"  - {p}")
        return False

    if not quiet:
        print(f"[PASS] {topology_path} is valid (with {INTENT_FILE}).")
    return True


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TOPOLOGY
    try:
        ok = validate(path)
    except (OSError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if ok else 1)
