"""Save live Prometheus samples after the lab demonstration. Run on the Docker host."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


def read(url):
    with urlopen(url, timeout=5) as response:
        return json.load(response)


def query(expression):
    response = read("http://127.0.0.1:9090/api/v1/query?" + urlencode({"query": expression}))
    if response["status"] != "success":
        raise RuntimeError(response)
    return response["data"]["result"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-repair", action="store_true")
    args = parser.parse_args()
    if read("http://127.0.0.1:3000/api/health")["database"] != "ok":
        raise RuntimeError("Grafana database unavailable")
    result = {}
    for name, expr, count in [
        ("up", 'up{job="teras"}', 1),
        ("collectors", "teras_collector_ok", 3),
        ("tx_bps", "rate(teras_uplink_tx_bytes_total[10s])*8", 6),
        ("rx_bps", "rate(teras_uplink_rx_bytes_total[10s])*8", 6),
        ("peak_tx_bps", "max_over_time((rate(teras_uplink_tx_bytes_total[10s])*8)[5m:2s])", 6),
        ("repairs", "teras_repairs_total", 1),
        ("disabled", "teras_repair_disabled", 1),
        ("state", "teras_guard_state", 1),
    ]:
        rows = query(expr)
        if len(rows) != count:
            raise RuntimeError(f"{name} returned {len(rows)} series. Expected {count}.")
        if name in ("up", "collectors") and any(float(r["value"][1]) != 1 for r in rows):
            raise RuntimeError(f"Unhealthy {name}")
        if name == "disabled" and float(rows[0]["value"][1]):
            raise RuntimeError("Repair guard is disabled")
        if name == "repairs" and args.require_repair and float(rows[0]["value"][1]) < 1:
            raise RuntimeError("No verified automatic repair yet")
        if name == "state" and rows[0]["metric"]["state"] not in ("healthy", "repaired"):
            raise RuntimeError(f"Inspect guard state {rows}")
        result[name] = rows
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    path = Path(__file__).parent / "evidence" / f"live-{stamp}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print("[PASS] Grafana health, Prometheus and six uplinks. Saved", path)


if __name__ == "__main__":
    main()
