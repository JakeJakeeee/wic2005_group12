"""
C3 ACL tests (IPv4 + IPv6)
- Starts dual-stack TCP acknowledgement and UDP echo services.
- Tests permitted and blocked traffic for both IPv4 and IPv6.
- Measures TCP round-trip time and throughput.
"""

import time


# Dual-stack test server running inside Mininet endpoint namespaces.
SERVER_CODE = r'''
import socket
import sys
import threading

tcp_ports = [int(p) for p in sys.argv[1].split(",") if p]
udp_port = int(sys.argv[2])

def handle_tcp(conn):
    try:
        while conn.recv(65536):
            pass
        conn.sendall(b"OK")
    except OSError:
        pass
    finally:
        conn.close()

def tcp_server(port, family):
    server = socket.socket(family, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        server.bind(("::", port))
    else:
        server.bind(("0.0.0.0", port))
    server.listen(20)

    while True:
        conn, _ = server.accept()
        threading.Thread(
            target=handle_tcp, args=(conn,), daemon=True
        ).start()

def udp_server(port, family):
    server = socket.socket(family, socket.SOCK_DGRAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        server.bind(("::", port))
    else:
        server.bind(("0.0.0.0", port))

    while True:
        data, address = server.recvfrom(65535)
        server.sendto(data, address)

for family in (socket.AF_INET, socket.AF_INET6):
    for port in tcp_ports:
        threading.Thread(
            target=tcp_server, args=(port, family), daemon=True
        ).start()
    if udp_port > 0:
        threading.Thread(
            target=udp_server, args=(udp_port, family), daemon=True
        ).start()

while True:
    threading.Event().wait(3600)
'''


def check(results, name, ok, detail=""):
    results.append((name, bool(ok), detail))
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}")
    if detail:
        print(f"       {detail}")


def start_services(host, tcp_ports=(), udp_port=0):
    """Start dual-stack TCP and UDP services inside a Mininet host."""
    ports = ",".join(str(p) for p in tcp_ports)

    proc = host.popen([
        "python3", "-u", "-c",
        SERVER_CODE, ports, str(udp_port)
    ])

    time.sleep(0.5)

    if proc.poll() is not None:
        raise RuntimeError(f"Test service failed to start on {host.name}")

    return proc


def test_tcp_connect(src_host, dst_ip, port, timeout=2):
    """Run a TCP client (IPv4 or IPv6) inside the source Mininet host."""
    code = """
import socket, sys
ip, port = sys.argv[1], int(sys.argv[2])
family = socket.AF_INET6 if ':' in ip else socket.AF_INET
s = socket.socket(family, socket.SOCK_STREAM)
s.settimeout(1.5)
s.connect((ip, port))
s.sendall(b'ACL-test')
s.shutdown(socket.SHUT_WR)
reply = s.recv(16)
s.close()
print('OK' if reply == b'OK' else 'BAD')
"""
    try:
        proc = src_host.popen(["python3", "-c", code, dst_ip, str(port)])
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode == 0 and b"OK" in output
    except Exception:
        return False


def test_udp_echo(src_host, dst_ip, port, timeout=2):
    """Run a UDP echo client (IPv4 or IPv6) inside the source Mininet host."""
    code = """
import socket, sys
ip, port = sys.argv[1], int(sys.argv[2])
family = socket.AF_INET6 if ':' in ip else socket.AF_INET
s = socket.socket(family, socket.SOCK_DGRAM)
s.settimeout(1.5)
s.sendto(b'UDP-ACL-test', (ip, port))
data, _ = s.recvfrom(1024)
s.close()
print('OK' if data == b'UDP-ACL-test' else 'BAD')
"""
    try:
        proc = src_host.popen(["python3", "-c", code, dst_ip, str(port)])
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode == 0 and b"OK" in output
    except Exception:
        return False


def measure_rtt(src_host, dst_ip, port=443, count=5):
    """Measure TCP request/response round-trip time in milliseconds."""
    samples = []

    for _ in range(count):
        start = time.perf_counter()
        if not test_tcp_connect(src_host, dst_ip, port):
            return None
        samples.append((time.perf_counter() - start) * 1000)

    return sum(samples) / len(samples)


def measure_throughput(src_host, dst_ip, port=443, total_mb=8):
    """Measure TCP sending throughput (Mbps) from a Mininet source host."""
    code = """
import socket, sys, time

ip = sys.argv[1]
port = int(sys.argv[2])
total = int(sys.argv[3]) * 1024 * 1024
chunk = b'X' * 65536
family = socket.AF_INET6 if ':' in ip else socket.AF_INET

s = socket.socket(family, socket.SOCK_STREAM)
s.settimeout(10)
start = time.perf_counter()
s.connect((ip, port))
sent = 0
while sent < total:
    n = min(len(chunk), total - sent)
    s.sendall(chunk[:n])
    sent += n
s.shutdown(socket.SHUT_WR)
reply = s.recv(16)
elapsed = time.perf_counter() - start
s.close()
if reply == b'OK' and elapsed > 0:
    mbps = (total * 8) / (elapsed * 1_000_000)
    print(f'{mbps:.2f}')
"""
    try:
        proc = src_host.popen([
            "python3", "-c", code, dst_ip, str(port), str(total_mb)
        ])
        output, _ = proc.communicate(timeout=15)
        text = output.decode("utf-8", errors="replace").strip()
        return float(text) if text else None
    except Exception:
        return None


def run_acl_tests(net, plan):
    """Run all IPv4 and IPv6 ACL policy tests and performance benchmarks."""
    print("\n*** Starting ACL test services")

    st1 = net.get("st1")
    st2 = net.get("st2")
    rs1 = net.get("rs1")
    rs2 = net.get("rs2")
    cam1 = net.get("cam1")
    cctv1 = net.get("cctv1")

    procs = []
    results = []

    try:
        procs.append(start_services(st2, tcp_ports=(443, 22), udp_port=514))
        procs.append(start_services(rs2, tcp_ports=(22, 443), udp_port=514))
        procs.append(start_services(cctv1, tcp_ports=(443, 22), udp_port=514))

        eps = plan["eps"]

        # --- IPv4 ACL Tests (9) ---
        st2_v4 = eps["st2"]["ip"]
        rs2_v4 = eps["rs2"]["ip"]
        cctv1_v4 = eps["cctv1"]["ip"]

        check(results, "Startup IPv4 TCP 443 allowed", test_tcp_connect(st1, st2_v4, 443))
        check(results, "Startup IPv4 TCP 22 blocked", not test_tcp_connect(st1, st2_v4, 22))
        check(results, "Research IPv4 TCP 22 allowed", test_tcp_connect(rs1, rs2_v4, 22))
        check(results, "Research IPv4 TCP 443 blocked", not test_tcp_connect(rs1, rs2_v4, 443))
        check(results, "Building Systems IPv4 UDP 514 allowed", test_udp_echo(cam1, cctv1_v4, 514))
        check(results, "Startup to Building Systems IPv4 TCP blocked", not test_tcp_connect(st1, cctv1_v4, 443))
        check(results, "Startup to Building Systems IPv4 UDP blocked", not test_udp_echo(st1, cctv1_v4, 514))
        check(results, "Research to Building Systems IPv4 TCP blocked", not test_tcp_connect(rs1, cctv1_v4, 22))
        check(results, "Research to Building Systems IPv4 UDP blocked", not test_udp_echo(rs1, cctv1_v4, 514))

        # --- IPv6 ACL Tests (9) ---
        st2_v6 = eps["st2"].get("ipv6")
        rs2_v6 = eps["rs2"].get("ipv6")
        cctv1_v6 = eps["cctv1"].get("ipv6")

        if st2_v6 and rs2_v6 and cctv1_v6:
            check(results, "Startup IPv6 TCP 443 allowed", test_tcp_connect(st1, st2_v6, 443))
            check(results, "Startup IPv6 TCP 22 blocked", not test_tcp_connect(st1, st2_v6, 22))
            check(results, "Research IPv6 TCP 22 allowed", test_tcp_connect(rs1, rs2_v6, 22))
            check(results, "Research IPv6 TCP 443 blocked", not test_tcp_connect(rs1, rs2_v6, 443))
            check(results, "Building Systems IPv6 UDP 514 allowed", test_udp_echo(cam1, cctv1_v6, 514))
            check(results, "Startup to Building Systems IPv6 TCP blocked", not test_tcp_connect(st1, cctv1_v6, 443))
            check(results, "Startup to Building Systems IPv6 UDP blocked", not test_udp_echo(st1, cctv1_v6, 514))
            check(results, "Research to Building Systems IPv6 TCP blocked", not test_tcp_connect(rs1, cctv1_v6, 22))
            check(results, "Research to Building Systems IPv6 UDP blocked", not test_udp_echo(rs1, cctv1_v6, 514))

        # --- Performance Measurements ---
        print("\n*** ACL performance measurements")
        rtt_v4 = measure_rtt(st1, st2_v4, port=443)
        tp_v4 = measure_throughput(st1, st2_v4, port=443)

        if rtt_v4 is not None:
            print(f"Average TCP round-trip time: {rtt_v4:.2f} ms")
        if tp_v4 is not None:
            print(f"TCP throughput: {tp_v4:.2f} Mbps")

        if st2_v6:
            rtt_v6 = measure_rtt(st1, st2_v6, port=443)
            tp_v6 = measure_throughput(st1, st2_v6, port=443)
            if rtt_v6 is not None:
                print(f"Average IPv6 TCP round-trip time: {rtt_v6:.2f} ms")
            if tp_v6 is not None:
                print(f"IPv6 TCP throughput: {tp_v6:.2f} Mbps")

        passed = sum(1 for _, ok, _ in results if ok)
        failed = len(results) - passed

        print("\n*** ACL test summary")
        print(f"Passed: {passed}/{len(results)}")
        print(f"Failed: {failed}/{len(results)}")

    finally:
        for proc in procs:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    return results
