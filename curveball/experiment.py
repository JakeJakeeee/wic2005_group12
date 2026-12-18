"""Measure the Group 12 uplinks in a temporary C3 OpenFlow network.

    python3 -B curveball/experiment.py --mode original
    python3 -B curveball/experiment.py --mode baseline
    python3 -B curveball/experiment.py --mode improved

Original checks the UDP block. Baseline and improved need a start-up UDP
permit in C1 and the C3 plan. This script does not install a curveball fix.
"""

import argparse
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
ROUNDS = 3
CALL_PORT = 5004
CALL_PPS = 50  # One 1,000-byte UDP payload every 20 ms (400 kbit/s).


def check_dependencies():
    """Check the required tools before starting Mininet."""
    for tool in ("iperf3", "ss", "tc", "ovs-ofctl", "ip", "yanglint", "mnexec"):
        if not shutil.which(tool):
            raise RuntimeError(f"Missing dependency: {tool}")
    subprocess.run(["iperf3", "--version"], check=True, stdout=subprocess.DEVNULL)


def checked(node, *args):
    """Run in the specified Mininet namespace. Never interpret errors as drops."""
    out, err, status = node.pexec(list(args))
    if status:
        raise RuntimeError(f"{node.name} {args[0]} exited {status}: {err or out}")
    return out.strip()


@contextmanager
def managed(proc):
    """Reap only the process we started, including on interruption."""
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def snapshot(hv, ports):
    """Read both physical members together. TX bytes are field 9 after the colon."""
    counters = {}
    for line in checked(hv, "cat", "/proc/net/dev").splitlines():
        name, _, values = line.strip().partition(":")
        if name in ports:
            fields = values.split()
            counters[name] = int(fields[8])
            print(name, "RX bytes", fields[0], "TX bytes", fields[8], "TX dropped", fields[11])
    return tuple(counters[p] for p in ports)


def inspect_network(net, plan, ports, mode):
    for endpoint in ("st1", "st2"):
        hv = net.get(plan["eps"][endpoint]["hv"])
        bond = checked(hv, "cat", "/proc/net/bonding/bond0")
        print(hv.name, bond)
        if "Bonding Mode:" not in bond or bond.count("MII Status: up") < 3:
            raise RuntimeError(f"{hv.name} needs two healthy bond members")
        if mode != "improved" and "active-backup" not in bond:
            raise RuntimeError(f"{hv.name} needs the original active-backup configuration")
        if mode == "improved" and endpoint == "st1" and "active-backup" in bond:
            raise RuntimeError("The upload source still uses active-backup. "
                               "Deploy the uplink fix before measuring improved mode.")
    source = net.get(plan["eps"]["st1"]["hv"])
    for port in ports:
        for kind in ("qdisc", "class"):
            print(port, kind, checked(source, "tc", "-s", kind, "show", "dev", port) or "(none)")
    snapshot(source, ports)


def drops(hv, bridge):
    flows = checked(hv, "ovs-ofctl", "-O", "OpenFlow13", "dump-flows", bridge)
    print(flows)
    matches = re.findall(r"n_packets=(\d+),[^\n]*priority=10,ip\s+actions=drop", flows)
    if len(matches) != 1:
        raise RuntimeError(f"Cannot identify the IPv4 default drop counter on {bridge}")
    return int(matches[0])


def check_call_policy(intent, plan, mode):
    """Check the actual C1 and C3 inputs. Never insert an exception for a test."""
    permits = [p for p in intent["policy"] if p["source-tenant"] == "startup"
               and p["action"] == "permit" and p["protocol"] in ("udp", "any")
               and p.get("port", CALL_PORT) == CALL_PORT]
    if mode == "original":
        if permits:
            raise ValueError("Original mode requires the original intent without a UDP call permit")
        return
    if not permits:
        raise ValueError("C1 has no start-up UDP 5004 permit. Use --mode original for this intent.")
    for policy in permits:
        if (policy["dest-tenant"] != "startup" or policy["protocol"] != "udp"
                or policy.get("port") != CALL_PORT):
            raise ValueError("The call permit must be limited to start-up UDP 5004")
        if policy not in plan["policies"]:
            raise ValueError(f"C3 did not select the C1 call policy {policy['name']}")


def check_udp(net, plan, port, allowed=False, source="st1", target="st2"):
    from C3 import acl_tests

    print(f"UDP {source} -> {target}, expected {'allowed' if allowed else 'blocked'}")
    src, dst = net.get(source), net.get(target)
    ep = plan["eps"][source]
    hv = net.get(ep["hv"])
    bridge = f"{hv.name}-br{ep['vni']}"
    address = plan["eps"][target]["ip"]
    with managed(acl_tests.start_services(dst, (port,), CALL_PORT)) as server:
        print(checked(dst, "ss", "-4", "-lntu"))
        if not acl_tests.test_tcp_connect(src, address, port):
            raise RuntimeError("TCP control failed")
        if not acl_tests.test_udp_echo(dst, "127.0.0.1", CALL_PORT):
            raise RuntimeError("Local UDP echo failed")
        print("TCP control and local UDP echo succeeded")
        if allowed:
            if not acl_tests.test_udp_echo(src, address, CALL_PORT):
                raise RuntimeError("Start-up UDP 5004 echo failed. Check the installed ACL.")
            print(f"UDP echo from {address}:{CALL_PORT} succeeded")
            return
        before = drops(hv, bridge)
        # Only a real receive timeout is an expected outcome. Other errors propagate.
        probe = """
import socket, sys
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.settimeout(1.5)
    s.connect((sys.argv[1], int(sys.argv[2])))
    for i in range(10):
        s.send(b'CALL')
    try:
        s.recv(64)
        print('REPLY')
    except socket.timeout:
        print('TIMEOUT')
"""
        result = checked(src, "python3", "-B", "-c", probe, address, str(CALL_PORT))
        time.sleep(1)
        delta = drops(hv, bridge) - before
        print(f"UDP {address}:{CALL_PORT}, sent 10, result {result}, IPv4 drop increase {delta}")
        if server.poll() is not None or not acl_tests.test_udp_echo(dst, "127.0.0.1", CALL_PORT):
            raise RuntimeError("UDP service did not survive the test")
        if result != "TIMEOUT" or delta != 10:
            raise RuntimeError("UDP blocking unconfirmed. Check policy and background traffic.")


def call_worker(role, src, dst, start, seconds):
    """Run inside st1 or st2. Both Mininet hosts share the lab's monotonic clock."""
    start, seconds = float(start), int(seconds)
    # Start half a second early and continue half a second past the TCP upload.
    first = start - 0.5
    samples = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        if role == "receive":
            sock.bind((dst, CALL_PORT))
            if time.monotonic() >= first:
                raise RuntimeError("UDP receiver started too late")
            end = start + seconds + 1
            while time.monotonic() < end:
                sock.settimeout(max(0.001, end - time.monotonic()))
                try:
                    packet, peer = sock.recvfrom(1500)
                except socket.timeout:
                    break
                arrived = time.monotonic()
                if peer[0] != src or len(packet) != 1000 or packet[:4] != b"CALL":
                    raise ValueError("Unexpected UDP traffic on the call port")
                seq = int.from_bytes(packet[4:8], "big")
                samples.append([seq, round((arrived - start) * 1000, 3)])
        else:
            sock.bind((src, 0))
            if time.monotonic() >= first:
                raise RuntimeError("UDP sender started too late")
            for seq in range((seconds + 1) * CALL_PPS):
                time.sleep(max(0, first + seq / CALL_PPS - time.monotonic()))
                packet = b"CALL" + seq.to_bytes(4, "big") + bytes(992)
                sent = time.monotonic()
                sock.sendto(packet, (dst, CALL_PORT))
                samples.append(round((sent - start) * 1000, 3))
    print(json.dumps(samples))


def call_metrics(sent, arrivals, seconds):
    """Use unique sequence numbers for loss and receive order for arrival gaps."""
    if len(sent) != (seconds + 1) * CALL_PPS or len(arrivals) < 2:
        raise ValueError("Incomplete call stream. Need a finished sender and at least two arrivals.")
    if not all(math.isfinite(t) for t in sent) or any(b < a for a, b in zip(sent, sent[1:])):
        raise ValueError("Invalid UDP send times")
    seen = set()
    times, delays = [], []
    for seq, arrived in arrivals:
        if not 0 <= seq < len(sent) or not math.isfinite(arrived) or arrived < sent[seq]:
            raise ValueError("Invalid UDP sequence number or arrival time")
        if seq in seen:
            continue
        seen.add(seq)
        times.append(arrived)
        delays.append(arrived - sent[seq])
    if len(times) < 2 or any(b < a for a, b in zip(times, times[1:])):
        raise ValueError("Invalid or insufficient UDP arrival times")
    lost = len(sent) - len(seen)
    # Subtract actual send times so sender scheduling jitter is visible separately.
    jitter = sum(abs(b - a) for a, b in zip(delays, delays[1:])) / (len(times) - 1)
    gap, at = max((b - a, a) for a, b in zip(times, times[1:]))
    send_gap = max(b - a for a, b in zip(sent, sent[1:]))
    return (f"UDP lost {lost}/{len(sent)} ({100 * lost / len(sent):.2f}%), "
            f"mean jitter {jitter:.2f} ms, max arrival gap {gap:.2f} ms at {at / 1000:.3f}s, "
            f"max sender gap {send_gap:.2f} ms")


def failover(net, plan, hv, ports, client, start, improved=False):
    """Simulate the switch-side fault at 10 s and restore at 20 s."""
    from C2 import build_network as c2

    switch = plan["hvs"][hv.name]["uplinks"][0]

    def wait_until(seconds):
        delay = start + seconds - time.monotonic()
        if delay <= 0:
            raise RuntimeError("Missed cable event deadline")
        try:
            client.wait(timeout=delay)
        except subprocess.TimeoutExpired:
            return
        raise RuntimeError("Upload ended before the scheduled cable event")

    def expect_active(port):
        if improved:
            # A sharing bond need not have a single 'Currently Active Slave'.
            for member in ports:
                flags = json.loads(checked(hv, "ip", "-j", "link", "show", "dev", member))[0]["flags"]
                expected_up = member == ports[1] or port == ports[0]
                print(f"{time.monotonic()-start:.3f}s {member} {flags}")
                if ("LOWER_UP" in flags) != expected_up:
                    raise RuntimeError(f"Unexpected carrier on {member}")
            return
        active = c2.active_uplink(net, hv.name, plan)
        print(f"{time.monotonic()-start:.3f}s active {active}")
        if active != port:
            raise RuntimeError(f"Expected active member {port}, got {active}")

    expect_active(ports[0])
    wait_until(10)
    try:
        c2.set_cable(net, hv.name, switch, "down")
        print(f"{time.monotonic()-start:.3f}s primary disconnected")
        time.sleep(1)
        expect_active(ports[1])
        first = snapshot(hv, ports)
        wait_until(20)
        last = snapshot(hv, ports)
    finally:
        c2.set_cable(net, hv.name, switch, "up")
        print(f"{time.monotonic()-start:.3f}s primary restored")
    time.sleep(1)
    expect_active(ports[0])
    if last[1] <= first[1]:
        raise RuntimeError("No backup TX traffic during the failure")


def metrics(raw, streams, seconds):
    """Use receiver throughput and sender retransmissions from a complete iperf3 run."""
    data = json.loads(raw)
    if "error" in data:
        raise RuntimeError(data["error"])
    end = data["end"]
    received = end["sum_received"]
    rate = received["bits_per_second"] / 1e6
    retr = end["sum_sent"]["retransmits"]
    if (len(end["streams"]) != streams or not seconds - 0.5 <= received["seconds"] <= seconds + 5
            or any(s["receiver"]["bytes"] <= 0 for s in end["streams"])
            or not math.isfinite(rate) or rate <= 0 or not isinstance(retr, int) or retr < 0):
        raise ValueError("Incomplete or invalid iperf3 result")
    phases = []
    if seconds == 30:
        # Approximate sender rates in the three scheduled windows using interval midpoints.
        intervals = [item["sum"] for item in data["intervals"]]
        for t in (0, 10, 20):
            window = [i for i in intervals if t <= (i["start"] + i["end"]) / 2 < t + 10]
            duration = sum(i["seconds"] for i in window)
            if not 9 <= duration <= 11:
                raise ValueError(f"Missing iperf3 samples around {t}s")
            mbps = sum(i["bytes"] for i in window) * 8 / duration / 1e6
            if not math.isfinite(mbps) or mbps <= 0:
                raise ValueError(f"No valid throughput in window starting at {t}s")
            phases.append(mbps)
    return rate, retr, phases


def upload(net, plan, ports, port, streams, cut, mode):
    hv = net.get(plan["eps"]["st1"]["hv"])
    seconds = 30 if cut else 20
    args = ["iperf3", "-c", plan["eps"]["st2"]["ip"], "-p", str(port),
            "-P", str(streams), "-t", str(seconds), "-i", "1", "-J"]
    print("st1", *args)
    call = mode != "original"
    with ExitStack() as stack:
        def launch(host, command):
            proc = net.get(host).popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return stack.enter_context(managed(proc))

        if call:
            start = time.monotonic() + 1
            workers = []
            for host, role in (("st2", "receive"), ("st1", "send")):
                command = [sys.executable, "-B", "-c",
                           "import sys; from curveball.experiment import call_worker; call_worker(*sys.argv[1:])",
                           role, plan["eps"]["st1"]["ip"], plan["eps"]["st2"]["ip"],
                           str(start), str(seconds)]
                workers.append(launch(host, command))
            time.sleep(max(0, start - time.monotonic()))
        before = snapshot(hv, ports)
        if not call:
            start = time.monotonic()
        elif time.monotonic() - start >= 0.5:
            raise RuntimeError("Missed the scheduled upload start")
        client = launch("st1", args)
        if cut:
            failover(net, plan, hv, ports, client, start, mode == "improved")
        raw, err = client.communicate(timeout=seconds + 10)
        print(raw.decode(errors="replace"), err.decode(errors="replace"))
        if client.returncode:
            raise RuntimeError(f"iperf3 exited {client.returncode}")
        after = snapshot(hv, ports)
        if call:
            samples = []
            for label, proc in zip(("arrivals [seq, ms]", "send times [ms]"), workers):
                out, error = proc.communicate(timeout=5)
                if proc.returncode:
                    raise RuntimeError(f"UDP {label} failed: {error.decode(errors='replace')}")
                samples.append(json.loads(out))
                print("UDP", label, out.decode().strip())
            arrivals, sent = samples
            quality = call_metrics(sent, arrivals, seconds)
    rate, retr, phases = metrics(raw, streams, seconds)
    tx = [b - a for a, b in zip(before, after)]
    if min(tx) < 0 or sum(tx) == 0:
        raise ValueError("Invalid TX counter changes")
    line = f"Receiver {rate:.2f} Mbps, TCP retransmissions {retr}"
    for name, count in zip(ports, tx):
        line += f", {name} TX +{count} bytes ({100*count/sum(tx):.2f}%)"
    if mode == "improved" and streams > 1 and not cut and min(tx) == 0:
        raise RuntimeError(f"An uplink stayed idle during parallel uploads: {line}")
    if cut:
        line += (", cable failure and recovery verified" if mode == "improved"
                 else ", primary -> backup -> primary verified")
        line += ", approximate sender Mbps before {:.2f}, during {:.2f}, after {:.2f}".format(*phases)
    if call:
        line += ", " + quality
    return rate, line


def run(directory, summary, mode):
    from C2 import build_network as c2, validate
    from C3 import network_builder as nb
    from C3.acl_tests import run_acl_tests
    from C3.openflow_acl import apply_acl_openflow

    print("Validating C1/C2 and checking C3 OpenFlow...", flush=True)
    with log_path(directory, "01-validation"):
        if not validate.validate(nb.TOPOLOGY_FILE):
            raise ValueError("C1 or C2 rejected the configuration")
        intent = nb.load_yaml(nb.INTENT_FILE)
        plan = nb.make_plan(intent, nb.load_yaml(nb.TOPOLOGY_FILE), "bond", "openflow")
        src, dst = plan["eps"]["st1"], plan["eps"]["st2"]
        if src["tenant"] != "startup" or dst["tenant"] != "startup" or src["hv"] == dst["hv"]:
            raise ValueError("Expected two start-up endpoints on different hypervisors")
        https = next(p for p in plan["policies"] if p["name"] == "allow-startup-https")
        port = int(https["port"])
        check_call_policy(intent, plan, mode)
        ports = [c2.uplink_port(src["hv"], sw) for sw in plan["hvs"][src["hv"]]["uplinks"]]
        if len(ports) != 2 or any(Path(f"/tmp/ovs_{h}").exists() for h in plan["hvs"]):
            raise RuntimeError("Expected two uplinks and a fresh isolated container")
    net = None
    try:
        with log_path(directory, "01-validation"):
            net = nb.build(plan)
            apply_acl_openflow(net, plan)
            print("Original C3 diagnostics. Negative tests alone do not prove an ACL drop.")
            checks = run_acl_tests(net, plan)
            if not checks or not all(ok for _, ok, _ in checks):
                raise RuntimeError("C3 checks failed or missing. See 01-validation.txt")
        summary.write(f"C1/C2 validation passed. C3 reported {len(checks)} successful checks.\n")
        print("Inspecting bonds, queues and UDP access...", flush=True)
        with log_path(directory, "02-bonding-qos"):
            inspect_network(net, plan, ports, mode)
        if mode == "original":
            with log_path(directory, "03-udp-blocked"):
                check_udp(net, plan, port)
            summary.write("OpenFlow enabled. UDP 5004 block observed. No UDP call quality measurement.\n")
        else:
            with log_path(directory, "03-udp-access"):
                check_udp(net, plan, port, allowed=True)
                ssh = next(p for p in plan["policies"] if p["name"] == "allow-research-ssh")
                check_udp(net, plan, int(ssh["port"]), source="rs1", target="rs2")
            summary.write("OpenFlow UDP 5004 allowed within start-up and blocked within research.\n")
            summary.write(f"st1 -> st2 IPv4 UDP, {CALL_PPS} packets/s, 1000 payload bytes. "
                          "Times relative to scheduled TCP start, including 0.5 s either side.\n"
                          "Jitter is the mean absolute change in one-way application delay.\n")
        summary.write("TX percentages are shares of bytes sent.\n")
        server = net.get("st2").popen(["iperf3", "-s", "-4", "-p", str(port)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with managed(server):
            for _ in range(30):
                if server.poll() is not None:
                    raise RuntimeError(server.stderr.read().decode(errors="replace"))
                if checked(net.get("st2"), "ss", "-H", "-4", "-lnt", "sport", "=", f":{port}"):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("iperf3 server did not listen")
            for name, streams, cut in (("04-single-upload", 1, False),
                                       ("05-multiple-uploads", 8, False), ("06-failover", 8, True)):
                rates = []
                for number in range(1, ROUNDS + 1):
                    print(f"{name} round {number}/{ROUNDS}", flush=True)
                    with log_path(directory, name):
                        print(f"Round {number}")
                        rate, line = upload(net, plan, ports, port, streams, cut, mode)
                        print(line)
                    print(line)
                    summary.write(f"{name} round {number} | {line}\n")
                    rates.append(rate)
                summary.write(f"{name} median receiver throughput {median(rates):.2f} Mbps\n\n")
    finally:
        try:
            nb.cleanup_ovs(plan)
        finally:
            if net is not None:
                net.stop()


@contextmanager
def log_path(directory, name):
    with (directory / f"{name}.txt").open("a", encoding="utf8") as log, redirect_stdout(log):
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=("original", "baseline", "improved"), default="original",
                        help="original (default) checks blocking. Other modes measure UDP calls.")
    mode = parser.parse_args().mode
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    folder = "before" if mode == "original" else mode
    directory = ROOT / "curveball" / "evidence" / folder / stamp
    directory.mkdir(parents=True)
    print(f"Evidence for {mode}: {directory}", flush=True)
    with (directory / "07-summary.txt").open("w", encoding="utf8", buffering=1) as summary:
        try:
            check_dependencies()
            summary.write(f"Experiment mode: {mode}\n")
            run(directory, summary, mode)
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            message = f"[INCOMPLETE] {type(exc).__name__}: {exc}"
            print(message, file=sys.stderr)
            summary.write(message + "\n")
            return 1
        summary.write(f"[COMPLETE] All {mode} experiments finished.\n")
    print(f"[COMPLETE] See {directory / '07-summary.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
