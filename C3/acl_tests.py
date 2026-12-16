
"""
C3 ACL tests
- Starts TCP acknowledgement and UDP echo services.
- Tests permitted and blocked traffic.
- Measures TCP round-trip time and throughput.
"""

import socket
import time


# All test services run inside the Mininet endpoint namespaces.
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

def tcp_server(port):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(20)

    while True:
        conn, _ = server.accept()
        threading.Thread(
            target=handle_tcp, args=(conn,), daemon=True
        ).start()

def udp_server(port):
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("0.0.0.0", port))

    while True:
        data, address = server.recvfrom(65535)
        server.sendto(data, address)

for port in tcp_ports:
    threading.Thread(
        target=tcp_server, args=(port,), daemon=True
    ).start()

threading.Thread(
    target=udp_server, args=(udp_port,), daemon=True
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
    """Start TCP and UDP services inside a Mininet host."""
    ports = ",".join(str(p) for p in tcp_ports)

    proc = host.popen([
        "python3", "-u", "-c",
        SERVER_CODE, ports, str(udp_port)
    ])

    time.sleep(0.5)

    if proc.poll() is not None:
        raise RuntimeError(
            f"Test service failed to start on {host.name}"
        )

    return proc




def test_tcp_connect(src_host, dst_ip, port, timeout=2):
    """Run the TCP client inside the source Mininet host."""
    code = """
import socket, sys
ip, port = sys.argv[1], int(sys.argv[2])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
s.connect((ip, port))
s.sendall(b'ACL-test')
s.shutdown(socket.SHUT_WR)
reply = s.recv(16)
s.close()
print('OK' if reply == b'OK' else 'BAD')
"""

    try:
        proc = src_host.popen([
            "python3", "-c", code, dst_ip, str(port)
        ])
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode == 0 and b"OK" in output
    except Exception:
        return False


def test_udp_echo(src_host, dst_ip, port, timeout=2):
    """Run the UDP client inside the source Mininet host."""
    code = """
import socket, sys
ip, port = sys.argv[1], int(sys.argv[2])
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(1.5)
s.sendto(b'UDP-ACL-test', (ip, port))
data, _ = s.recvfrom(1024)
s.close()
print('OK' if data == b'UDP-ACL-test' else 'BAD')
"""

    try:
        proc = src_host.popen([
            "python3", "-c", code, dst_ip, str(port)
        ])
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
    """Measure TCP sending throughput from a Mininet source host."""
    code = """
import socket, sys, time

ip = sys.argv[1]
port = int(sys.argv[2])
total = int(sys.argv[3]) * 1024 * 1024
chunk = b'X' * 65536
sent = 0

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(20)
s.connect((ip, port))

start = time.perf_counter()

while sent < total:
    data = chunk[:min(len(chunk), total - sent)]
    s.sendall(data)
    sent += len(data)

s.shutdown(socket.SHUT_WR)
reply = s.recv(16)
elapsed = time.perf_counter() - start
s.close()

if reply != b'OK' or elapsed <= 0:
    raise RuntimeError('Receiver did not acknowledge data')

print((sent * 8) / elapsed / 1000000)
"""

    try:
        proc = src_host.popen([
            "python3", "-c", code,
            dst_ip, str(port), str(total_mb)
        ])
        output, _ = proc.communicate(timeout=30)

        if proc.returncode != 0:
            return None

        return float(output.strip().splitlines()[-1])

    except Exception:
        return None



def run_acl_tests(net, plan):
    """Run C3 policy tests and return the test results."""

    results = []
    eps = plan["eps"]

    st1 = net.get("st1")
    st2 = net.get("st2")
    rs1 = net.get("rs1")
    rs2 = net.get("rs2")
    cam1 = net.get("cam1")
    cctv1 = net.get("cctv1")

    # Start real test services.
    print("\n*** Starting ACL test services")

    services = []
    services.append(start_services(st2, tcp_ports=[443, 22]))
    services.append(start_services(rs2, tcp_ports=[22, 443]))
    services.append(start_services(cam1, tcp_ports=[443], udp_port=514))
    services.append(start_services(cctv1, udp_port=514))

    time.sleep(0.5)

    # 1. Startup -> Startup: HTTPS allowed.
    check(
        results,
        "Startup TCP 443 allowed",
        test_tcp_connect(st1, eps["st2"]["ip"], 443)
    )

    # 2. Startup -> Startup: SSH not allowed.
    check(
        results,
        "Startup TCP 22 blocked",
        not test_tcp_connect(st1, eps["st2"]["ip"], 22)
    )

    # 3. Research -> Research: SSH allowed.
    check(
        results,
        "Research TCP 22 allowed",
        test_tcp_connect(rs1, eps["rs2"]["ip"], 22)
    )

    # 4. Research -> Research: HTTPS not allowed.
    check(
        results,
        "Research TCP 443 blocked",
        not test_tcp_connect(rs1, eps["rs2"]["ip"], 443)
    )

    # 5. Building Systems -> Building Systems: UDP 514 allowed.
    # cam1 and cctv1 are on different hypervisors.
    check(
        results,
        "Building Systems UDP 514 allowed",
        test_udp_echo(cam1, eps["cctv1"]["ip"], 514)
    )

    # 6-7. Startup -> Building Systems blocked.
    check(
        results,
        "Startup to Building Systems TCP blocked",
        not test_tcp_connect(st1, eps["cam1"]["ip"], 443)
    )

    check(
        results,
        "Startup to Building Systems UDP blocked",
        not test_udp_echo(st1, eps["cam1"]["ip"], 514)
    )

    # 8-9. Research -> Building Systems blocked.
    check(
        results,
        "Research to Building Systems TCP blocked",
        not test_tcp_connect(rs1, eps["cam1"]["ip"], 443)
    )

    check(
        results,
        "Research to Building Systems UDP blocked",
        not test_udp_echo(rs1, eps["cam1"]["ip"], 514)
    )

    # 10. Measure performance only if the permitted TCP service works.
    print("\n*** ACL performance measurements")

    if test_tcp_connect(st1, eps["st2"]["ip"], 443):
        rtt = measure_rtt(st1, eps["st2"]["ip"], 443)
        throughput = measure_throughput(
            st1, eps["st2"]["ip"], 443, total_mb=8
        )

        if rtt is not None:
            print(f"Average TCP round-trip time: {rtt:.2f} ms")
        else:
            print("TCP round-trip measurement failed")

        if throughput is not None:
            print(f"TCP throughput: {throughput:.2f} Mbps")
        else:
            print("TCP throughput measurement failed")
    else:
        print("Performance test skipped: permitted TCP 443 is unavailable")

    print("\n*** ACL test summary")
    passed = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - passed

    print(f"Passed: {passed}/{len(results)}")
    print(f"Failed: {failed}/{len(results)}")

    # Stop background test services.
    for proc in services:
        if proc.poll() is None:
            proc.terminate()

    return results
