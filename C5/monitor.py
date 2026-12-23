"""Read Mininet namespace counters independently of C4's serialized control loop."""
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time

from C4 import pipeline

FILTERS = sorted(["ipv4-src", "ipv4-dst", "ipv6-src", "ipv6-dst"])
INTERVAL = 5
CONFIRMATIONS = 3
COOLDOWN = 60
WINDOW = 600
LIMIT = 3


def counters(text, ports):
    """Linux /proc/PID/net/dev reports counters in that process's network namespace."""
    result = {}
    for line in text.splitlines():
        name, sep, data = line.partition(":")
        name = name.strip()
        if sep and name in ports:
            fields = data.split()
            if len(fields) != 16 or name in result:
                raise ValueError("Invalid interface statistics")
            result[name] = tuple(int(fields[i]) for i in (0, 8, 11))
    if set(result) != set(ports):
        raise ValueError("Missing uplink statistics")
    return result


class Guard:
    """Only restore one completely missing set of C2 call filters."""

    def __init__(self, client, desired, paths, clock=time.monotonic):
        self.client, self.desired, self.paths = client, desired, paths
        self.clock = clock
        self.history = deque()
        self.pending = None
        self.count = self.attempts = self.repairs = 0
        self.disabled = False
        self.state = "starting"
        self.last_check = 0

    def reset(self):
        self.pending, self.count = None, 0

    def poll(self):
        try:
            self.state = self._check()
            self.last_check = time.time()
        except Exception:
            self.reset()
            self.state = "error"
            raise
        return self.state

    def _check(self):
        desired = self.desired()  # C1 and C2 validation, C4 policy and layout checks
        actual = self.client.get()
        changes = pipeline.differences(actual, desired)
        if not changes:
            self.reset()
            return "healthy"
        path = next(iter(changes))
        if (len(changes) != 1 or path not in self.paths or
                actual[path] != [] or desired[path] != FILTERS):
            self.reset()
            return "manual"
        signature = pipeline.digest([actual, desired])
        if self.pending != signature:
            self.pending, self.count = signature, 0
        self.count += 1
        if self.disabled:
            return "disabled"
        if self.count < CONFIRMATIONS:
            return "pending"
        now = self.clock()
        while self.history and now - self.history[0] >= WINDOW:
            self.history.popleft()
        if len(self.history) >= LIMIT:
            self.disabled = True
            return "disabled"
        if self.history and now - self.history[-1] < COOLDOWN:
            return "cooldown"
        pipeline.show_plan(actual, desired)
        print(f"[C5] Confirmed missing filters on {path}. Applying one gNMI Set.", flush=True)
        self.history.append(now)
        self.attempts += 1
        self.reset()
        try:
            # Target.apply rechecks the digest and the complete diff before any write.
            self.client.set(changes, signature)
            pipeline.verify(self.client, desired)
        except Exception:
            self.disabled = True  # outcome uncertain, leave investigation to the operator
            raise
        self.repairs += 1
        return "repaired"

    def status(self):
        return dict(state=self.state, confirmations=self.count, attempts=self.attempts,
                    repairs=self.repairs, disabled=int(self.disabled), last_check=self.last_check)


def metrics(sources, status):
    lines = []
    names = ("rx_bytes", "tx_bytes", "tx_dropped")
    for name in names:
        lines.append(f"# TYPE teras_uplink_{name}_total counter")
    for hv, (source, ports) in sources.items():
        try:
            snapshot = counters(source.read_text(), ports)
        except (OSError, ValueError):
            lines.append(f'teras_collector_ok{{hv={json.dumps(hv)}}} 0')
            continue
        lines.append(f'teras_collector_ok{{hv={json.dumps(hv)}}} 1')
        for port, values in snapshot.items():
            labels = f'hv={json.dumps(hv)},port={json.dumps(port)}'
            for name, value in zip(names, values):
                lines.append(f"teras_uplink_{name}_total{{{labels}}} {value}")
    lines.extend([
        "# TYPE teras_repair_attempts_total counter",
        f"teras_repair_attempts_total {status['attempts']}",
        "# TYPE teras_repairs_total counter",
        f"teras_repairs_total {status['repairs']}",
        f"teras_repair_disabled {status['disabled']}",
        f"teras_last_check_seconds {status['last_check']}",
        f"teras_drift_confirmations {status['confirmations']}",
        f'teras_guard_state{{state={json.dumps(status["state"])}}} 1',
    ])
    return ("\n".join(lines) + "\n").encode()


def handler(collect):
    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = collect()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    return Endpoint


@contextmanager
def running(network, client, desired, commands, directory):
    sources = {hv: (Path(f"/proc/{network.net.get(hv).pid}/net/dev"), ports)
               for hv, ports in network.ports.items()}
    paths = {f"{hv}/{port}/priority" for hv, ports in network.ports.items() for port in ports}
    guard = Guard(client, desired, paths)
    snapshot = guard.status()
    stop = threading.Event()

    def watch():
        nonlocal snapshot
        previous = None
        while not stop.is_set():
            with commands:
                if stop.is_set():
                    return
                error = None
                try:
                    guard.poll()
                except Exception as exc:
                    error = str(exc)
                snapshot = guard.status()
                record = dict(snapshot, utc=datetime.now(timezone.utc).isoformat(), error=error)
                try:
                    with (directory / "monitor.jsonl").open("a", encoding="utf8") as log:
                        print(json.dumps(record), file=log)
                except OSError as exc:
                    guard.disabled = True
                    print(f"[C5] Audit log unavailable. Repairs disabled. {exc}", flush=True)
                if snapshot["state"] != previous or error:
                    print("[C5]", record, flush=True)
                previous = snapshot["state"]
            stop.wait(INTERVAL)

    # Separate reader so counters stay visible while C4 is busy running traffic tests.
    with ThreadingHTTPServer(("0.0.0.0", 9108), handler(lambda: metrics(sources, snapshot))) as server:
        threads = [threading.Thread(target=server.serve_forever), threading.Thread(target=watch)]
        for thread in threads:
            thread.start()
        try:
            print("[C5] /metrics on port 9108. Automatic call priority repair enabled.")
            yield lambda: snapshot
        finally:
            stop.set()
            server.shutdown()
            for thread in threads:
                thread.join()
