"""C4 client. Run from the repository root. The lab supplies a live gNMI client."""
import argparse
from copy import deepcopy
from difflib import unified_diff
import hashlib
import json
from pathlib import Path
import stat
import sys
import tempfile

import yaml
from C1.validate import validate_intent
from C2 import validate
from C4.network import unsupported_bonds
from C6.security import check_roles


class Rejected(ValueError):
    """Invalid or unsupported input, as distinct from a broken validation tool."""


PROTECTED = {
    "allow-startup-https": ("startup", "startup", "permit", "tcp", 443),
    "allow-startup-video-call": ("startup", "startup", "permit", "udp", 5004),
    "allow-research-ssh": ("research", "research", "permit", "tcp", 22),
    "allow-building-sensors": ("building-systems", "building-systems", "permit", "udp", 514),
    "deny-startup-to-building": ("startup", "building-systems", "deny", "any", None),
    "deny-research-to-building": ("research", "building-systems", "deny", "any", None),
}


def check_policies(intent):
    """Keep the six C3 services and guardrails intact, including at lab startup."""
    try:
        check_roles(intent)
    except ValueError as exc:
        raise Rejected(str(exc)) from exc
    required = PROTECTED.copy()
    tenants = {t["name"] for t in intent["tenant"]}
    seen = set()
    for policy in intent.get("policy", []):
        name = policy["name"]
        src, dst = policy["source-tenant"], policy["dest-tenant"]
        action, proto, port = policy["action"], policy["protocol"], policy.get("port")
        if name in required:
            if (src, dst, action, proto, port) != required.pop(name):
                raise Rejected(f"Cannot change protected policy {name}")
        elif (src != dst or src not in tenants or action != "permit"
              or proto not in ("tcp", "udp") or type(port) is not int or not 1 <= port <= 65535):
            raise Rejected(f"{name} needs a same-tenant TCP or UDP permit with one port")
        if action == "permit":
            service = (src, proto, port)
            if service in seen:
                raise Rejected(f"Duplicate service {src} {proto}/{port}")
            if service in (("research", "udp", 5004), ("startup", "tcp", 22)):
                raise Rejected(f"{name} conflicts with a required C3 isolation check")
            seen.add(service)
    if required:
        raise Rejected("Missing protected policies: " + ", ".join(required))


def policy_edit(command, intent, original):
    """Prepare a single same-tenant service edit without writing to disk."""
    words = command.split()
    if (len(words) < 2 or words[0] != "policy"
            or len(words) != {"add": 5, "modify": 6, "remove": 5}.get(words[1])):
        raise Rejected("Use policy add/remove TENANT tcp|udp PORT or policy modify TENANT tcp|udp OLD NEW")
    _, action, tenant, proto, *ports = words
    if tenant not in {t["name"] for t in intent["tenant"]} or proto not in ("tcp", "udp"):
        raise Rejected("Use an existing tenant and tcp or udp")
    if not all(p.isascii() and p.isdigit() and len(p) <= 5 and 1 <= int(p) <= 65535 for p in ports):
        raise Rejected("Ports must be integers from 1 to 65535")
    old, new = int(ports[0]), int(ports[-1])
    # Edit a copy so the original intent is still available if the user cancels.
    candidate = deepcopy(intent)
    policies = candidate["policy"]
    matches = {p["port"]: i for i, p in enumerate(policies)
               if p["source-tenant"] == tenant and p["protocol"] == proto and p["action"] == "permit"}
    index = matches.get(old)
    if any(policies[matches[p]]["name"] in PROTECTED for p in (old, new) if p in matches):
        raise Rejected("The six original policies are protected")
    if action == "modify" and index is None and new not in matches:
        raise Rejected(f"No {tenant} {proto}/{old} permit to modify")
    # A repeated command can already be satisfied. Keep the YAML exactly as it was.
    if ((action == "add" and index is not None) or (action != "add" and index is None)
            or (action == "modify" and old == new)):
        return original, candidate

    generated = f"allow-{tenant}-{proto}-{new}"
    if action == "add":
        policies.insert(0, {"name": generated, "source-tenant": tenant, "dest-tenant": tenant,
                            "protocol": proto, "port": new, "action": "permit"})
    elif action == "remove":
        policies.pop(index)
    else:
        policies[index]["port"] = new
        if policies[index]["name"] == f"allow-{tenant}-{proto}-{old}":
            policies[index]["name"] = generated
    if len({p["name"] for p in policies}) != len(policies):
        raise Rejected("Policy name already in use")
    check_policies(candidate)
    data = edit_yaml(original, action, index, policies)
    if yaml.safe_load(data) != candidate:
        raise Rejected("Cannot safely edit this YAML layout. Use the manual workflow.")
    return data, candidate


def edit_yaml(original, action, index, policies):
    # PyYAML's normal dump would erase unrelated comments. Use its source
    # positions to splice just this item, then reparse to check the result.
    text = original.decode("utf-8")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    items = [v for k, v in root.value if k.value == "policy"]
    if len(items) != 1 or items[0].flow_style:
        raise Rejected("Use the C1 block-list format for policy commands")
    lines = text.splitlines(keepends=True)
    if action == "add":
        position = items[0].start_mark
        newline = "\r\n" if "\r\n" in text else "\n"
        block = yaml.safe_dump([policies[0]], sort_keys=False, width=1000)
        lines.insert(position.line, "".join(" " * position.column + s + newline
                                            for s in block.splitlines()))
        text = "".join(lines)
    else:
        item = items[0].value[index]
        if item.flow_style:
            raise Rejected("Use a block mapping for this policy")
        if action == "remove":
            last = item.value[-1][1].end_mark.line
            # Keep standalone comments belonging to neighbouring policies.
            for line in range(item.start_mark.line, last + 1):
                if not lines[line].lstrip().startswith("#"):
                    lines[line] = ""
            text = "".join(lines)
        else:
            policy = policies[index]
            for key, value in reversed(item.value):
                if key.value in ("name", "port") and str(policy[key.value]) != value.value:
                    text = text[:value.start_mark.index] + str(policy[key.value]) + text[value.end_mark.index:]
    return text.encode("utf-8")


def validate_candidate(data, intent, topology):
    """Run C1 and C2 without changing the live input path used by the server."""
    with tempfile.TemporaryDirectory() as tmp:
        draft = Path(tmp) / "candidate.yaml"
        draft.write_bytes(data)
        if not validate_intent(str(draft)):
            raise Rejected("C1 rejected the proposed policy")
    valid, reason = validate.check_yang(intent, topology)
    if not valid:
        raise Rejected(reason)
    problems = validate.check_python(intent, topology)
    if problems:
        raise Rejected(", ".join(problems))


def replace_intent(path, expected, data):
    """Use a same-directory rename so readers never see half a YAML document."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        draft = Path(stream.name)
    try:
        draft.write_bytes(data)
        draft.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.is_symlink() or path.read_bytes() != expected:
            raise RuntimeError("Intent changed externally. Refusing to overwrite it.")
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


def check(*, quiet=False):
    """CHECK validates and returns the C1 intent and C2 topology."""
    files = [Path(validate.INTENT_FILE), Path(validate.DEFAULT_TOPOLOGY),
             Path(validate.INTENT_YANG), Path(validate.TOPOLOGY_YANG)]
    # Remember the input files so we can detect edits made while validation runs.
    before = [f.read_bytes() for f in files]
    if not validate.validate(validate.DEFAULT_TOPOLOGY, quiet=quiet):
        raise Rejected("C1 or C2 rejected the configuration")
    if before != [f.read_bytes() for f in files]:
        raise RuntimeError("Configuration changed during CHECK. Retry.")
    intent, topology = map(yaml.safe_load, before[:2])
    underlay = topology["underlay"]
    rules = underlay.get("priority-traffic", [])
    # C2 YANG requires balance-tlb and startup UDP 5004. C4 renders one
    # priority rule and needs at least 1 Mbps for each of the two queues.
    if len(rules) != 1 or underlay.get("uplink-mbps", 0) < 2:
        raise Rejected("C4 needs one priority rule and at least 2 Mbps per uplink")
    check_policies(intent)
    return intent, topology


def digest(value):
    # The same settings should give the same plan ID even if their keys appear in a different order.
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def differences(actual, desired):
    if not desired or actual.keys() != desired.keys():
        raise RuntimeError("Incomplete or unexpected gNMI configuration")
    # An empty result means the running network already matches the desired settings.
    return {path: value for path, value in desired.items() if actual[path] != value}


def show_plan(actual, desired):
    changes = differences(actual, desired)
    noun = "setting" if len(changes) == 1 else "settings"
    print(f"PLAN - {len(changes)} changed {noun}")
    priorities = [path for path in changes if path.endswith("/priority")]
    if priorities:
        print(f"  Uplinks with call priority changes - {len(priorities)}")
    for path, value in changes.items():
        before = actual[path]
        if path.endswith("/bond"):
            if before["mode"] != value["mode"]:
                print(f"  {path} mode {before['mode']} -> {value['mode']}")
            else:
                print(f"  {path} ({value['mode']})")
            for key in value:
                if key != "mode" and key in before and before[key] != value[key]:
                    print(f"    {key} {before[key]} -> {value[key]}")
        elif path.endswith("/priority"):
            print(f"  {path} {', '.join(before) or 'off'} -> {', '.join(value) or 'off'}")
        elif path.endswith("/queues"):
            print(f"  {path} (rates in kbit/s)")
            for name in sorted(before.keys() | value.keys()):
                if before.get(name) != value.get(name):
                    print(f"    {name} {before.get(name, 'absent')} -> {value.get(name, 'absent')}")
        elif path.endswith(("/acl", "/call")):
            print(f"  {path}")
            old, new = set(before), set(value)
            for sign, rules in (("-", old - new), ("+", new - old)):
                for rule in sorted(rules):
                    print(f"    {sign} {rule}")
        else:
            print(f"  {path}  {actual[path]} -> {value}")
    return changes


def plan(client, desired, *, for_apply=False):
    """PLAN reads the running network through gNMI Get and shows the differences."""
    actual = client.get()
    changes = show_plan(actual, desired)
    # We can show an unfamiliar bond in PLAN, but APPLY needs a safe way to restore it.
    blocked = unsupported_bonds(actual)
    if blocked:
        reason = f"Unsupported bond mode on {', '.join(blocked)}. Cannot guarantee rollback."
        if for_apply:
            raise Rejected(f"[BLOCKED] {reason} No changes made.")
        print(f"[BLOCKED] {reason} Deployment disabled.")
    # The server checks this ID to reject a plan that changed after review.
    plan_id = digest([actual, desired])
    return changes, plan_id


def approve(confirm):
    if confirm("Type apply to approve this exact plan > ").strip() != "apply":
        raise RuntimeError("Cancelled before Set")


def apply(client, changes, plan_id, confirm=input):
    """APPLY sends one approved gNMI Set, or skips the write if nothing changed."""
    if not changes:
        print("APPLY - zero Set requests")
        return
    approve(confirm)
    print("APPLY - sending approved changes through gNMI")
    client.set(changes, plan_id)
    print("APPLY - one gNMI Set")


def verify(client, desired):
    """VERIFY requests live traffic tests and compares fresh settings with the goal."""
    print("VERIFY - reading live settings and testing IPv4, IPv6 and tenant isolation")
    actual = client.get(health=True)
    if differences(actual, desired):
        raise RuntimeError("VERIFY failed. Running configuration differs from intent.")
    print("[PASS] VERIFY - configuration, dual-stack services and tenant isolation")


def run_policy(command, client, render, confirm=input):
    """Keep the saved intent and the approved live change together."""
    path = Path(validate.INTENT_FILE)
    original = path.read_bytes()
    intent, topology = check()
    if path.read_bytes() != original:
        raise RuntimeError("Intent changed during CHECK. Retry.")
    data, candidate = policy_edit(command, intent, original)
    if data != original:
        validate_candidate(data, candidate, topology)
    previous = render(intent, topology)
    desired = render(candidate, topology)
    actual = client.get()
    # Resolve earlier differences first so the approved change covers only this policy.
    if differences(actual, previous):
        show_plan(actual, previous)
        raise Rejected("Pending changes or drift. Review with plan and reconcile with apply first.")
    changes = show_plan(actual, desired)
    if data == original:
        print("Policy already in requested state. No YAML write. APPLY - zero Set requests")
        verify(client, desired)
        return 0
    if not changes or any(not key.endswith("/acl") for key in changes):
        raise Rejected("Expected only additional ACL changes")
    print(f"Proposed edit to {path}")
    for line in unified_diff(original.decode().splitlines(), data.decode().splitlines(),
                             fromfile="current", tofile="proposed", n=1, lineterm=""):
        print(line)
    approve(confirm)
    # Someone may have changed the files or network while the approval prompt was open.
    if check() != (intent, topology) or client.get() != previous:
        raise RuntimeError("Stale plan. Review again.")
    replace_intent(path, original, data)
    try:
        # The server independently validates the saved YAML and the reviewed plan.
        print("APPLY - sending approved policy through gNMI")
        client.set(changes, digest([previous, desired]))
        print("APPLY - one gNMI Set")
        verify(client, desired)
        if path.read_bytes() != data:
            raise RuntimeError("Intent changed during deployment")
    except (Exception, KeyboardInterrupt) as error:
        try:
            replace_intent(path, data, original)
            # Set normally rolls back on the server. A lost reply or failed
            # client VERIFY can instead leave the approved change installed.
            current = client.get()
            if current == desired:
                client.set(differences(current, previous), digest([current, previous]))
            elif current != previous:
                raise RuntimeError("Unexpected live changes. Refusing to overwrite them.")
            verify(client, previous)
            if path.read_bytes() != original:
                raise RuntimeError("Intent changed during recovery")
        except (Exception, KeyboardInterrupt) as recovery:
            raise RuntimeError(f"Policy change failed ({error}). Recovery unverified: {recovery}") from recovery
        raise RuntimeError(f"Policy change failed ({error}). Previous YAML and network verified.") from error
    print(f"[PASS] Saved and verified {path}")
    return len(changes)


def run(command, client, render, confirm=input):
    """Run a lab command, with explicit approval for deployment."""
    print("CHECK - validating C1 intent and C2 topology")
    if command.split()[:1] == ["policy"]:
        return run_policy(command, client, render, confirm)
    intent, topology = check()
    # Turn the YAML settings into the same format that gNMI Get returns.
    desired = render(intent, topology)
    changes, plan_id = plan(client, desired, for_apply=command == "apply")

    # PLAN and drift stop here so you can review differences without changing the network.
    if command in ("plan", "drift"):
        if command == "drift":
            print("[DRIFT] Desired and running settings differ" if changes else "[PASS] No drift")
        return len(changes)
    if command == "apply":
        apply(client, changes, plan_id, confirm)
    elif command != "verify":
        raise ValueError("Unknown command")

    # Even when apply skipped the write, check that traffic still works.
    verify(client, desired)
    return len(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check"])
    parser.parse_args()
    try:
        check()
        print("[PASS] CHECK")
        return 0
    except Rejected as exc:
        print(f"[REJECTED] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
