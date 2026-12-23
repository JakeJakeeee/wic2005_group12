"""Start a new C4 Mininet lab with the current C1 intent and C2 topology by default."""
import argparse
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import threading
from unittest.mock import patch
import zipfile

import yaml
from C2 import validate
from C4 import pipeline
from C4.gnmi_server import Target, connect
from C4.network import Network
from curveball import experiment

# SHA-256 of the two files at c7d03ea with LF line endings.
BASELINE = {
    "C2/topology.yaml": "d1cd620e17aa0f5e7ae3afaed15a25c1f2ecd02fb72802a70496ce1624cfe976",
    "C2/c2-topology.yang": "5a7320a531a3f81c4dd34f2528c3ae8ebfdb0d14eefaa650a1fbcb3273b3eb22",
}


def archive_files(archive):
    result = {}
    with zipfile.ZipFile(archive) as source:
        for name, expected in BASELINE.items():
            if source.namelist().count(name) != 1 or source.getinfo(name).file_size > 100_000:
                raise ValueError(f"Missing, repeated or oversized baseline file {name}")
            data = source.read(name).replace(b"\r\n", b"\n")
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f"{name} does not match c7d03ea")
            result[name] = data
    return result


def historical(archive, intent):
    """Run unchanged C2 validation in isolation for lab boot only."""
    files = archive_files(archive)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / "C1").mkdir()
        (directory / "C2").mkdir()
        for name in ("C1/validate.py", "C1/intent.yang", "C2/validate.py"):
            shutil.copyfile(name, directory / name)
        (directory / "C1/teras.yaml").write_text(json.dumps(intent), encoding="utf8")
        for name, data in files.items():
            (directory / name).write_bytes(data)
        result = subprocess.run([sys.executable, "-B", "C2/validate.py"], cwd=directory,
                                text=True, capture_output=True)
        print(result.stdout, end="")
        if result.returncode:
            raise RuntimeError(f"Historical validation failed ({result.returncode}) {result.stderr}")
    original = yaml.safe_load(files["C2/topology.yaml"])
    # The old design is valid for starting the demo. Today's rules must reject it for deployment.
    valid, reason = validate.check_yang(intent, original)
    if valid or not any(rule in reason for rule in ("bond-mode must be balance-tlb",
                                                   "must be in priority-traffic")):
        raise RuntimeError(f"Expected current C2 to reject the historical bond. {reason}")
    print("[PASS] c7d03ea passed historical validation and failed current C2 validation")
    print(reason)
    return original


def layout(topology):
    fixed = deepcopy(topology)
    # Ignore settings C4 can change live when checking that the network layout stayed the same.
    for key in ("bond-mode", "priority-traffic", "uplink-mbps"):
        fixed["underlay"].pop(key, None)
    return fixed


def render_live(network, intent, topology, current_intent, current_topology):
    """Allow policy edits without changing the running lab's topology."""
    from C3 import network_builder as nb

    if (any(current_intent[key] != intent[key] for key in ("tenant", "site"))
            or layout(current_topology) != layout(topology)):
        raise ValueError("C4 cannot change tenants, addresses, MTU or topology live")
    plan = nb.make_plan(current_intent, current_topology, "bond", "openflow")
    # C3 selects its six baseline policies. Only C4 renders additional validated
    # permits, so they are deployed by Set even when present before lab startup.
    plan["policies"] = current_intent["policy"]
    return network.desired(plan)


def fault(network, command):
    """Controlled out-of-band deletion, restricted to the disposable lab."""
    # Simulate a manual change by removing live rules while leaving the YAML untouched.
    before = network.read()
    suffix = {"fault remove-call-priority": "/priority", "fault remove-call-acl": "/call",
              "fault remove-extra-acl": "/acl"}[command]
    path = next((p for p in before if p.endswith(suffix) and before[p]), None)
    if path is None:
        raise RuntimeError("No matching rules to remove. Apply the desired plan first.")
    network.write(path, [])
    if network.read() != {**before, path: []}:
        raise RuntimeError("Fault did not reproduce the expected difference")
    print(f"[TEST FAULT] Removed {path}")


def rollback_test(client, network, render):
    import grpc
    desired = render(*pipeline.check())
    previous = client.get()
    changes = pipeline.show_plan(previous, desired)
    if not changes:
        raise RuntimeError("Rollback needs a pending change. Try fault remove-call-priority first.")
    if input("Type test to apply the plan and force VERIFY to fail > ") != "test":
        raise RuntimeError("Cancelled")
    real_verify = network.verify

    def fail_once(snapshot):
        # Wait until the new settings are visible, then force the real server to roll them back.
        if snapshot == desired:
            raise RuntimeError("Injected VERIFY failure")
        # Use the normal traffic checks when the server verifies the restored settings.
        real_verify(snapshot)

    with patch.object(network, "verify", side_effect=fail_once):
        try:
            client.set(changes, pipeline.digest([previous, desired]))
        except grpc.RpcError as exc:
            print(exc.details())
            if (exc.code() != grpc.StatusCode.ABORTED or
                    "Injected VERIFY failure. Previous settings restored and verified." not in exc.details()):
                raise
        else:
            raise RuntimeError("Expected Set to abort")
    if client.get() != previous:
        raise RuntimeError("Previous configuration was not restored")
    print("[PASS] Rollback confirmed by a fresh Get")


def curveball(network, directory):
    """Exercise the deployed instance. experiment.run() would build a second network."""
    if not hasattr(experiment, "queue_sample"):
        raise RuntimeError("test-curveball requires the updated curveball/experiment.py with queue_sample")
    experiment.check_dependencies("improved")
    net, plan = network.net, network.plan
    port = next(p["port"] for p in plan["policies"] if p["name"] == "allow-startup-https")
    ports = network.ports[plan["eps"]["st1"]["hv"]]
    host = net.get("st2")
    server = host.popen(["iperf3", "-s", "-4", "-p", str(port)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    with experiment.managed(server):
        for _ in range(30):
            if server.poll() is not None:
                raise RuntimeError(server.stderr.read().decode(errors="replace"))
            if experiment.checked(host, "ss", "-H", "-4", "-lnt", "sport", "=", f":{port}"):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("iperf3 did not start")
        # Zero streams means a call alone. True means disconnect the uplink carrying the call.
        for streams, cut in [(0, False), (1, False), (8, False), (8, True)]:
            print(f"Uploads {streams}, cut call uplink {cut}", flush=True)
            with experiment.log_path(directory, f"uploads-{streams}-cut-{cut}"):
                _, line = experiment.upload(net, plan, ports, port, streams, cut, "improved")
                print(line)
            print(line)


def session(args, directory):
    from C3 import network_builder as nb, openflow_acl

    intent, topology = pipeline.check()
    # Only the historical demos start with a different topology from the deployment goal.
    start = topology
    if args.baseline is not None:
        start = historical(args.baseline, intent)
        if layout(start) != layout(topology):
            raise ValueError("Unsupported layout or MTU change")
        print("Starting historical active-backup demo")
    else:
        print("Starting current network from C1/teras.yaml and C2/topology.yaml")
    initial = nb.make_plan(intent, start, "bond", "openflow")
    if args.original:
        # Reproduce the earlier noqueue condition without editing the archived YAML.
        initial["uplink_mbps"] = None
    plan = nb.make_plan(intent, topology, "bond", "openflow")
    experiment.check_call_policy(intent, plan, "improved")
    if any(Path(f"/tmp/ovs_{hv}").exists() for hv in plan["hvs"]):
        raise RuntimeError("Use a fresh isolated course container")
    net = nb.build(initial)
    try:
        openflow_acl.apply_acl_openflow(net, initial)
        network = Network(net, plan)

        def render(current_intent, current_topology):
            return render_live(network, intent, topology, current_intent, current_topology)

        # Start the server and client together so one terminal can run the whole demo.
        target = Target(network, lambda: render(*pipeline.check()))
        with connect(target) as client, ExitStack() as stack:
            actual = client.get()
            expected = network.desired({**plan, "uplink_mbps": start["underlay"]["uplink-mbps"]})
            if args.baseline is not None:
                for hv, ports in network.ports.items():
                    # Hash and dynamic settings are inactive in active-backup. Keep their live values.
                    expected[f"{hv}/bond"] = dict(actual[f"{hv}/bond"], mode="active-backup",
                                                  primary=ports[0], miimon=100)
                    for port in ports:
                        expected[f"{hv}/{port}/priority"] = []
                        if args.original:
                            expected[f"{hv}/{port}/queues"] = {}
            print("Initial live settings", json.dumps(actual, sort_keys=True))
            if pipeline.differences(actual, expected):
                pipeline.show_plan(actual, expected)
                raise RuntimeError("Running network differs from the requested starting configuration")
            network.verify(actual)
            if len(intent["policy"]) > len(initial["policies"]):
                print("Additional C1 permits are pending. Review with plan and deploy with apply.")
            if args.original:
                for path in actual:
                    if path.endswith("/call"):
                        network.write(path, [])
                        expected[path] = []
                port = next(p["port"] for p in initial["policies"] if p["name"] == "allow-startup-https")
                experiment.check_udp(net, initial, port)
                if client.get() != expected:
                    raise RuntimeError("Could not reproduce original network conditions")
                print("[TEST] Recreated noqueue and missing call ACLs on both bridges")
                print("Live test baseline", json.dumps(expected, sort_keys=True))
            print("gNMI ready on 127.0.0.1:9339")
            print("check | plan | apply | verify | drift | test-rollback | test-curveball")
            print("policy add/remove TENANT tcp|udp PORT | policy modify TENANT tcp|udp OLD NEW")
            print("fault remove-call-priority | fault remove-call-acl | fault remove-extra-acl | exit")
            print("test-security | monitor-status (with --monitor)")
            commands = threading.Lock()
            status = None
            if args.monitor:
                from C5.monitor import running
                def monitor_goal():
                    return render(*pipeline.check(quiet=True))

                status = stack.enter_context(running(network, client, monitor_goal, commands, directory))
            had_error = False
            while True:
                command = input("C4> ").strip()
                if not command:
                    continue
                print("Command", command)
                if command == "exit":
                    if had_error:
                        raise RuntimeError("One or more lab commands failed. See session.txt")
                    return
                # Release this lock while waiting for input so C5 can poll an idle lab.
                with commands:
                    try:
                        if command == "monitor-status":
                            print(status() if status else "Start the lab with --monitor to enable C5")
                        elif command == "test-security":
                            from C6.security import demonstrate
                            demonstrate(client, render)
                        elif command == "check":
                            render(*pipeline.check())
                        elif command in ("fault remove-call-priority", "fault remove-call-acl",
                                         "fault remove-extra-acl"):
                            with target.lock:
                                if target.blocked:
                                    raise RuntimeError("Writes blocked")
                                if pipeline.differences(network.read(), target.desired()):
                                    raise RuntimeError("Only inject a fault after a successful deployment")
                                fault(network, command)
                        elif command == "test-rollback":
                            rollback_test(client, network, render)
                        elif command == "test-curveball":
                            pipeline.run("verify", client, render)
                            try:
                                with target.lock:
                                    curveball(network, directory)
                            finally:
                                pipeline.run("verify", client, render)
                            print("[PASS] Curveball traffic checks completed. Review the measured call quality.")
                        elif command in ("plan", "apply", "verify", "drift") or command.split()[0] == "policy":
                            pipeline.run(command, client, render)
                        else:
                            print("Unknown command")
                    except Exception as exc:
                        had_error = True
                        print(f"[ERROR] {exc}")
                        if target.blocked:
                            raise
    finally:
        try:
            nb.cleanup_ovs(initial)
        finally:
            net.stop()


class Transcript:
    def __init__(self, log):
        self.log = log
        self.console = sys.stdout

    # Show the output in the terminal and keep a copy in session.txt.
    def write(self, text):
        self.log.write(text)
        return self.console.write(text)

    def flush(self):
        self.log.flush()
        self.console.flush()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", metavar="ZIP", help="Start the active-backup demo from the c7d03ea ZIP")
    parser.add_argument("--original", action="store_true", help="Recreate no rate limit and blocked calls")
    parser.add_argument("--monitor", action="store_true",
                        help="Serve C5 metrics on port 9108 and repair missing call filters")
    args = parser.parse_args(argv)
    if args.original and args.baseline is None:
        parser.error("--original requires --baseline ZIP")
    return args


def main():
    args = parse_args()
    if not hasattr(experiment, "queue_sample"):
        print("[INFO] Older experiment.py detected. Only test-curveball is unavailable.")
    import grpc
    from pygnmi.spec.v080 import gnmi_pb2_grpc
    if not shutil.which("openssl"):
        raise RuntimeError("OpenSSL is required")
    # Give each run a separate folder so earlier evidence stays intact.
    directory = Path("C4/evidence") / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    directory.mkdir(parents=True)
    with (directory / "session.txt").open("x", encoding="utf8", buffering=1) as log:
        with redirect_stdout(Transcript(log)):
            print("Evidence", directory)
            try:
                session(args, directory)
            except BaseException as exc:
                print(f"[INCOMPLETE] {type(exc).__name__} {exc}")
                raise


if __name__ == "__main__":
    main()
