"""
C3 ACL tests (IPv4 + IPv6)
- Starts dual-stack TCP acknowledgement and UDP echo services.
- Tests permitted and blocked traffic for both IPv4 and IPv6 (including UDP 5004 video call).
- Measures TCP request time, TCP throughput, and UDP 5004 video call performance under load.
"""

from contextlib import ExitStack
import math
import re
import select
import signal
import subprocess
import time


# Dual-stack test server running inside Mininet endpoint namespaces.
SERVER_CODE = r'''
import socket
import sys
import threading

tcp_ports = [int(p) for p in sys.argv[1].split(",") if p]
udp_ports = [int(p) for p in sys.argv[2].split(",") if p]

def handle_tcp(conn):
    try:
        while conn.recv(65536):
            pass
        conn.sendall(b"OK")
    except OSError:
        pass
    finally:
        conn.close()

def tcp_server(server):
    while True:
        conn, _ = server.accept()
        threading.Thread(target=handle_tcp, args=(conn,), daemon=True).start()

def udp_server(server):
    while True:
        data, address = server.recvfrom(65535)
        server.sendto(data, address)

# Bind in the main thread. A failed bind must stop the entire service.
for family in (socket.AF_INET, socket.AF_INET6):
    services = [(port, True) for port in tcp_ports] + [(port, False) for port in udp_ports]
    for port, tcp in services:
        server = socket.socket(family, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM)
        if tcp:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        server.bind(("::" if family == socket.AF_INET6 else "0.0.0.0", port))
        if tcp:
            server.listen(20)
        threading.Thread(target=tcp_server if tcp else udp_server,
                         args=(server,), daemon=True).start()
print("READY", flush=True)

while True:
    threading.Event().wait(3600)
'''


# Runs simultaneous TCP uploads alongside a steady UDP 5004 video-call stream.
VIDEO_LOAD_CODE = r'''
import json
import select
import socket
import sys
import threading
import time

dst_ip = sys.argv[1]
tcp_port = int(sys.argv[2])
udp_port = int(sys.argv[3])
duration = float(sys.argv[4])
interval_ms = float(sys.argv[5])
num_uploads = int(sys.argv[6])

family = socket.AF_INET6 if ":" in dst_ip else socket.AF_INET
stop_event = threading.Event()
upload_bytes = [0] * num_uploads
upload_errors = []

def upload_worker(idx):
    chunk = b"U" * 65536
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect((dst_ip, tcp_port))
            while not stop_event.is_set():
                s.sendall(chunk)
                upload_bytes[idx] += len(chunk)
            s.shutdown(socket.SHUT_WR)
            s.recv(16)
    except OSError as exc:
        upload_errors.append(str(exc))

threads = [threading.Thread(target=upload_worker, args=(i,), daemon=True) for i in range(num_uploads)]
start_time = time.perf_counter()
for t in threads:
    t.start()

# Give uploads a brief moment to saturate the uplink before starting the call probe.
time.sleep(0.3)

interval_s = interval_ms / 1000.0
total_packets = int(duration / interval_s)
recv_times = []
sent = 0

with socket.socket(family, socket.SOCK_DGRAM) as udp:
    udp.setblocking(False)
    udp.connect((dst_ip, udp_port))
    next_send = time.perf_counter()
    for seq in range(total_packets):
        now = time.perf_counter()
        if next_send > now:
            while time.perf_counter() < next_send:
                wait = max(0.0, next_send - time.perf_counter())
                ready, _, _ = select.select([udp], [], [], min(wait, 0.005))
                if ready:
                    try:
                        udp.recv(2048)
                        recv_times.append(time.perf_counter())
                    except OSError:
                        pass
        payload = f"{seq:06d}".encode() + b"V" * 160
        try:
            udp.send(payload)
            sent += 1
        except OSError:
            pass
        next_send += interval_s

    # Drain late packets for 0.4 s.
    drain_until = time.perf_counter() + 0.4
    while time.perf_counter() < drain_until:
        ready, _, _ = select.select([udp], [], [], 0.02)
        if ready:
            try:
                udp.recv(2048)
                recv_times.append(time.perf_counter())
            except OSError:
                pass

stop_event.set()
for t in threads:
    t.join(timeout=6)
total_elapsed = time.perf_counter() - start_time

received = len(recv_times)
loss_pct = ((sent - received) / sent * 100.0) if sent else 100.0
gaps_ms = [(recv_times[i] - recv_times[i - 1]) * 1000.0 for i in range(1, len(recv_times))]
max_gap_ms = max(gaps_ms) if gaps_ms else 0.0
avg_jitter_ms = (sum(abs(g - interval_ms) for g in gaps_ms) / len(gaps_ms)) if gaps_ms else 0.0
upload_mbps = (sum(upload_bytes) * 8.0) / (total_elapsed * 1_000_000.0) if total_elapsed > 0 else 0.0

print(json.dumps({
    "sent": sent,
    "received": received,
    "loss_pct": loss_pct,
    "max_gap_ms": max_gap_ms,
    "avg_jitter_ms": avg_jitter_ms,
    "upload_mbps": upload_mbps,
    "errors": upload_errors,
}))
'''


def check(results, name, ok, detail=""):
    results.append((name, bool(ok), detail))
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}")
    if detail:
        print(f"       {detail}")


def start_services(host, tcp_ports=(), udp_ports=(), udp_port=None):
    """Start dual-stack TCP and UDP services inside a Mininet host."""
    if isinstance(tcp_ports, int):
        tcp_ports = (tcp_ports,)
    if udp_port is not None:
        udp_ports = (udp_port,)
    elif isinstance(udp_ports, int):
        udp_ports = (udp_ports,)
    elif udp_ports is None:
        udp_ports = ()

    t_ports = ",".join(str(p) for p in tcp_ports)
    u_ports = ",".join(str(p) for p in udp_ports)

    proc = host.popen([
        "python3", "-u", "-c",
        SERVER_CODE, t_ports, u_ports
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    try:
        if not select.select([proc.stdout], [], [], 5)[0]:
            raise RuntimeError(f"Service startup timed out on {host.name}")
        if proc.stdout.readline().strip() != b"READY" or proc.poll() is not None:
            if proc.poll() is None:
                proc.terminate()
            _, err = proc.communicate(timeout=2)
            raise RuntimeError(f"Service unavailable on {host.name}: {err.decode().strip()}")
        return proc
    except BaseException:
        stop_process(proc)
        raise


def stop_process(proc):
    """Reap clients, services and packet captures even after timeouts."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()


# A socket timeout is a candidate for a blocked test. A failed process, a
# connection refusal or a broken reply is an error, even for negative tests.
CLIENT_CODE = r'''
import errno, socket, sys, time
protocol, ip, port, source, size = sys.argv[1:]
tcp = protocol == "tcp"
family = socket.AF_INET6 if ":" in ip else socket.AF_INET
with socket.socket(family, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as s:
    s.settimeout(10 if int(size) else 1.5)
    if int(source):
        s.bind(("::" if family == socket.AF_INET6 else "0.0.0.0", int(source)))
    chunk = b"X" * 65536
    connected = False
    start = time.perf_counter()
    try:
        s.connect((ip, int(port)))
        connected = True
        if int(size):
            remaining = int(size)
            while remaining:
                n = min(len(chunk), remaining)
                s.sendall(chunk[:n])
                remaining -= n
        else:
            s.sendall(b"ACL-test")
        if tcp:
            s.shutdown(socket.SHUT_WR)
        reply = s.recv(16)
        elapsed = time.perf_counter() - start
        if reply != (b"OK" if tcp else b"ACL-test"):
            raise RuntimeError("Unexpected reply")
        print(elapsed)
    except TimeoutError:
        if tcp and connected:
            raise RuntimeError("TCP service accepted the connection but did not reply")
        print("TIMEOUT")
    except OSError as exc:
        if exc.errno != errno.ENETUNREACH:
            raise
        print("NO_ROUTE")
'''


def probe(host, protocol, ip, port, timeout=4, source=0, size=0):
    """Return elapsed seconds, TIMEOUT or NO_ROUTE. Raise on client errors."""
    args = ["python3", "-c", CLIENT_CODE, protocol, ip, str(port), str(source), str(size)]
    proc = host.popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        stop_process(proc)
        raise
    if proc.returncode:
        raise RuntimeError(f"{host.name} {protocol} {ip}:{port} failed "
                           f"(exit {proc.returncode}): {err.decode().strip()}")
    result = out.decode().strip()
    if result in ("TIMEOUT", "NO_ROUTE"):
        return result
    seconds = float(result)
    if not math.isfinite(seconds) or seconds <= 0:
        raise RuntimeError(f"Invalid client time: {result}")
    return seconds


def test_tcp_connect(src_host, dst_ip, port, timeout=2):
    return isinstance(probe(src_host, "tcp", dst_ip, port, timeout), float)


def test_udp_echo(src_host, dst_ip, port, timeout=2):
    return isinstance(probe(src_host, "udp", dst_ip, port, timeout), float)


def measure_rtt(src_host, dst_ip, port=443, count=5):
    """Mean connect-through-reply time, excluding Python startup."""
    samples = [probe(src_host, "tcp", dst_ip, port) for _ in range(count)]
    if not all(isinstance(s, float) for s in samples):
        raise RuntimeError(f"Incomplete TCP response measurement for {dst_ip}")
    return sum(samples) * 1000 / len(samples)


def measure_throughput(src_host, dst_ip, port=443, total_mb=8):
    size = total_mb * 1024 * 1024
    elapsed = probe(src_host, "tcp", dst_ip, port, timeout=15, size=size)
    if not isinstance(elapsed, float):
        raise RuntimeError(f"Throughput measurement failed for {dst_ip}: {elapsed}")
    return size * 8 / (elapsed * 1_000_000)


def read_uplink_tx_bytes(net, hv, switches):
    """Read TX byte counters on each of a hypervisor's underlay uplinks."""
    from C3.network_builder import checked, uplink_port

    node = net.get(hv)
    stats = {}
    for sw in switches:
        port = uplink_port(hv, sw)
        raw = checked(node, f"cat /sys/class/net/{port}/statistics/tx_bytes")
        stats[port] = int(raw)
    return stats


def measure_video_call_under_load(net, plan, src, dst, tcp_port, udp_port,
                                  key="ip", duration=4.0, interval_ms=20, num_uploads=4):
    """Measure UDP 5004 call quality and uplink utilization during simultaneous TCP uploads."""
    import json

    hv = plan["eps"][src]["hv"]
    switches = plan["hvs"][hv]["uplinks"][:2]
    dst_ip = plan["eps"][dst][key]

    before_tx = read_uplink_tx_bytes(net, hv, switches)

    args = [
        "python3", "-c", VIDEO_LOAD_CODE,
        dst_ip, str(tcp_port), str(udp_port),
        str(duration), str(interval_ms), str(num_uploads),
    ]
    proc = net.get(src).popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(timeout=duration + 15)
    except BaseException:
        stop_process(proc)
        raise
    if proc.returncode:
        raise RuntimeError(f"Video load test failed on {src}: {err.decode().strip()}")

    after_tx = read_uplink_tx_bytes(net, hv, switches)
    metrics = json.loads(out.decode().strip())
    metrics["uplink_mb"] = {
        port: (after_tx[port] - before_tx[port]) / (1024.0 * 1024.0)
        for port in before_tx
    }
    return metrics


def require_service(host, protocol, ip, port):
    """Check the socket inside the destination without relying on IPv6 loopback."""
    from C3.network_builder import checked

    family = "-6" if ":" in ip else "-4"
    option, state = {"tcp": ("-t", "LISTEN"), "udp": ("-u", "UNCONN")}[protocol]
    sockets = checked(host, f"ss -H -n -l {family} {option}")
    # ss prints the local address before the peer. Accept the endpoint itself
    # or a wildcard binding for the selected family, never a loopback-only bind.
    wildcard = "::" if family == "-6" else "0.0.0.0"
    for line in sockets.splitlines():
        fields = line.split()
        if len(fields) < 5 or state not in fields[:2]:
            continue
        address, _, local_port = fields[-2].rpartition(":")
        if local_port == str(port) and address.strip("[]") in (ip, wildcard, "*"):
            return
    raise RuntimeError(f"Service unavailable on {host.name} {ip} {protocol}/{port}: no matching socket")


def drop_count(net, plan, src, key, building=False):
    """Read the relevant deny counter on the source hypervisor."""
    from C3.network_builder import checked

    ep = plan["eps"][src]
    hv = ep["hv"]
    if plan["acl"] == "static":
        text = checked(net.get(hv), f"nft list chain netdev c3_acl in_{src}")
        prefix = "ip daddr " if key == "ip" else "ip6 daddr "
        if not building:
            prefix = "counter packets "
        lines = [line for line in text.splitlines()
                 if line.strip().startswith(prefix) and " drop" in line]
        pattern = r"counter packets (\d+)"
    else:
        bridge = f"{hv}-br{ep['vni']}"
        text = checked(net.get(hv), f"ovs-ofctl -O OpenFlow13 dump-flows {bridge}")
        priority = 300 if building else 10
        family = "ip" if key == "ip" else "ipv6"
        match = rf"priority={priority},{family}(?:,|\s)"
        lines = [line for line in text.splitlines()
                 if re.search(match, line) and "actions=drop" in line]
        pattern = r"n_packets=(\d+)"
    if len(lines) != 1 or not (count := re.search(pattern, lines[0])):
        raise RuntimeError(f"Cannot read {src} {key} drop counter")
    return int(count.group(1))


def check_denied(results, net, plan, name, src, dst, key, protocol, port,
                 building=False, source=0):
    ip = plan["eps"][dst][key]
    require_service(net.get(dst), protocol, ip, port)
    before = drop_count(net, plan, src, key, building)
    result = probe(net.get(src), protocol, ip, port, source=source)
    if building and result == "NO_ROUTE":
        check(results, name + " (no route)", True, "ACL hit not demonstrated.")
        return
    after = drop_count(net, plan, src, key, building)
    ok = result == "TIMEOUT" and after > before
    check(results, name, ok, f"Client result {result}, drop counter {before} -> {after}")


def check_delivery(results, net, plan, src, dst, key, protocol, port, name):
    """Confirm delivery to the correct tenant even when IPs are identical."""
    eps = plan["eps"]
    family = "ip" if key == "ip" else "ip6"
    captures = {}
    counts = {}
    with ExitStack() as cleanup:
        for ep in eps:
            if ep == src:
                continue
            args = [
                "tcpdump", "--immediate-mode", "-nn", "-v", "-l", "-i", f"{ep}-eth0",
                "ether", "src", eps[src]["mac"], "and", family, "and",
                protocol, "dst", "port", str(port),
            ]
            proc = net.get(ep).popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            cleanup.callback(stop_process, proc)
            if not select.select([proc.stderr], [], [], 4)[0]:
                raise RuntimeError(f"Capture startup timed out on {ep}")
            message = proc.stderr.readline()
            if b"listening on" not in message:
                raise RuntimeError(f"Capture unavailable on {ep}: {message.decode()}")
            captures[ep] = proc

        result = probe(net.get(src), protocol, eps[dst][key], port)
        time.sleep(0.2)
        for ep, proc in captures.items():
            if proc.poll() is not None:
                raise RuntimeError(f"Capture stopped early on {ep}")
            proc.send_signal(signal.SIGINT)
            _, err = proc.communicate(timeout=3)
            captured = re.search(rb"(?m)^(\d+) packets? captured", err)
            if proc.returncode or not captured or not re.search(rb"(?m)^0 packets dropped by kernel", err):
                raise RuntimeError(f"Capture failed on {ep}: {err.decode()}")
            counts[ep] = int(captured[1])

    recipients = {ep for ep, count in counts.items() if count > 0}
    check(results, name, isinstance(result, float) and recipients == {dst},
          f"Expected {dst}, packets by endpoint {counts}")


def test_backup(results, net, plan, services):
    """Exercise C2's bond using the actual allowed services rather than ping."""
    from C2 import build_network as c2

    hv = plan["eps"][services[0][0]]["hv"]
    hv_node = net.get(hv)
    sw1, sw2 = plan["hvs"][hv]["uplinks"][:2]
    port1, port2 = c2.uplink_port(hv, sw1), c2.uplink_port(hv, sw2)

    def wait_for_state(expected_up):
        for _ in range(30):
            state = {}
            for port in (port1, port2):
                out, err, status = hv_node.pexec(["ip", "-j", "link", "show", "dev", port])
                if status:
                    raise RuntimeError(f"{hv} ip link show {port} failed: {err or out}")
                flags = json.loads(out)[0].get("flags", [])
                state[port] = "LOWER_UP" in flags
            if state == expected_up:
                return True
            time.sleep(0.1)
        return False

    if not wait_for_state({port1: True, port2: True}):
        raise RuntimeError(f"Both uplinks unavailable on {hv}")
    try:
        c2.set_cable(net, hv, sw1, "down")
        check(results, f"{hv} failed over to {sw2}", wait_for_state({port1: False, port2: True}))
        for src, dst, protocol, port in services:
            for key, family in FAMILIES:
                ip = plan["eps"][dst][key]
                result = probe(net.get(src), protocol, ip, port)
                check(results, f"Backup {src} to {dst} {family} {protocol}/{port}",
                      isinstance(result, float))
    finally:
        c2.set_cable(net, hv, sw1, "up")
        check(results, f"{hv} both uplinks restored ({sw1}, {sw2})",
              wait_for_state({port1: True, port2: True}))

FAMILIES = (("ip", "IPv4"), ("ipv6", "IPv6"))


def service_pairs(plan):
    """Use C1 policy ports and C2's source-then-destination endpoint order."""
    policies = {p["name"]: p for p in plan["policies"]}
    pairs = []
    for name in (
        "allow-startup-https",
        "allow-startup-video-call",
        "allow-research-ssh",
        "allow-building-sensors",
    ):
        policy = policies[name]
        tenant = policy["source-tenant"]
        hosts = [ep for ep, data in plan["eps"].items() if data["tenant"] == tenant]
        if len(hosts) != 2:
            raise ValueError(f"Expected two test endpoints for {tenant}")
        pairs.append((*hosts, policy["protocol"], int(policy["port"])))
    if [p[2] for p in pairs] != ["tcp", "udp", "tcp", "udp"] or pairs[0][3] == pairs[2][3]:
        raise ValueError("C3 needs two distinct TCP services and two UDP services (video call + sensors)")
    return pairs


def run_acl_tests(net, plan):
    print("\n*** Starting ACL test services")
    results = []
    eps = plan["eps"]
    services = service_pairs(plan)
    startup, startup_video, research, building = services
    tcp_ports = (startup[3], research[3])
    udp_ports = (startup_video[3], building[3])
    sensor = building[3]
    video_port = startup_video[3]

    with ExitStack() as cleanup:
        for dst in dict.fromkeys(dst for _, dst, _, _ in services):
            host = net.get(dst)
            cleanup.callback(stop_process, start_services(host, tcp_ports, udp_ports))
            for key, _ in FAMILIES:
                for port in tcp_ports:
                    require_service(host, "tcp", eps[dst][key], port)
                for port in udp_ports:
                    require_service(host, "udp", eps[dst][key], port)

        # Also listen on a low, prohibited UDP port to test the return rule.
        sensor_host = net.get(building[1])
        low_port = next((p for p in tcp_ports if p < 32768 and p not in udp_ports), None)
        if low_port is None:
            raise ValueError("Expected a distinct low port for the UDP denial test")
        cleanup.callback(stop_process, start_services(sensor_host, udp_ports=(low_port,)))

        for key, family in FAMILIES:
            for src, dst, protocol, port in services:
                tenant = eps[src]["tenant"]
                label = " (video call)" if port == video_port else ""
                check_delivery(results, net, plan, src, dst, key, protocol, port,
                               f"{tenant} {family} {protocol}/{port}{label} allowed, correct recipient")

            for pair, other in ((startup, research), (research, startup)):
                src, dst, _, port = pair
                tenant = eps[src]["tenant"]
                denied_port = other[3]
                check_denied(results, net, plan, f"{tenant} {family} TCP {denied_port} blocked",
                             src, dst, key, "tcp", denied_port)
                check_denied(results, net, plan, f"{tenant} {family} unsolicited TCP SYN blocked",
                             src, dst, key, "tcp", denied_port, source=port)
                for protocol, dest_port in (("tcp", port), ("udp", sensor)):
                    check_denied(results, net, plan,
                                 f"{tenant} to building {family} {protocol}/{dest_port} blocked",
                                 src, building[1], key, protocol, dest_port, building=True)

            check_denied(results, net, plan, f"Building {family} unsolicited UDP to low port blocked",
                         building[0], building[1], key, "udp", low_port, source=sensor)

        if plan.get("test_failover"):
            test_backup(results, net, plan, services)

        if all(ok for _, ok, _ in results):
            print("\n*** ACL performance measurements")
            src, dst, _, port = startup
            for key, family in FAMILIES:
                ip = eps[dst][key]
                response = measure_rtt(net.get(src), ip, port)
                throughput = measure_throughput(net.get(src), ip, port)
                print(f"Average {family} TCP response time: {response:.4f} ms")
                print(f"{family} TCP throughput: {throughput:.2f} Mbps")

            print(f"\n*** UDP {video_port} video call under simultaneous TCP uploads")
            vload = measure_video_call_under_load(net, plan, src, dst, port, video_port)
            uplink_items = list(vload["uplink_mb"].items())
            u1_name, u1_mb = uplink_items[0]
            u2_name, u2_mb = uplink_items[1]
            print(f"Video call upload throughput: {vload['upload_mbps']:.2f} Mbps")
            print(f"Video call uplink TX ({u1_name} / {u2_name}): {u1_mb:.2f} MB / {u2_mb:.2f} MB")
            print(f"Video call packet loss: {vload['loss_pct']:.2f} %")
            print(f"Video call max packet gap: {vload['max_gap_ms']:.2f} ms")
            print(f"Video call avg jitter: {vload['avg_jitter_ms']:.2f} ms")

    return results
