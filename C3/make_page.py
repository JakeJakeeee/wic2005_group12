#!/usr/bin/env python3
"""Generate a C3 HTML report from dual-stack ACL test evidence."""

from __future__ import annotations

import argparse
from datetime import datetime
import html
import json
import math
from statistics import median
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile


BASE_DIR = Path(__file__).resolve().parent
EVIDENCE_DIR = BASE_DIR / "evidence"
BUILD_SCRIPT = BASE_DIR / "build_network.py"
SITE_PAGE = BASE_DIR.parent / "docs" / "c3" / "index.html"


def parse_log_text(text: str, mode_hint: str = "") -> dict[str, Any]:
    """Parse stdout text produced by C3/build_network.py (IPv4 + IPv6)."""
    mode_match = re.search(r"ACL mode\s*:\s*(\S+)", text)
    mode = mode_match.group(1).lower() if mode_match else mode_hint

    install_match = re.search(r"ACL installation time:\s*([0-9.]+)\s*ms", text)
    rtt_v4_match = re.search(r"(?:Average|Median) (?:IPv4 )?TCP (?:response|round-trip) time:\s*([0-9.]+)\s*ms", text)
    tp_v4_match = re.search(r"(?m)^(?:IPv4 )?TCP throughput:\s*([0-9.]+)\s*Mbps", text)
    rtt_v6_match = re.search(r"(?:Average|Median) IPv6 TCP (?:response|round-trip) time:\s*([0-9.]+)\s*ms", text)
    tp_v6_match = re.search(r"IPv6 TCP throughput:\s*([0-9.]+)\s*Mbps", text)

    if not (install_match and rtt_v4_match and tp_v4_match):
        raise ValueError(
            f"Could not find complete ACL metrics in '{mode or 'unknown'}' log. "
            "Make sure build_network.py finished running the ACL tests."
        )

    # Optional UDP 5004 video call under load metrics.
    vc_up_match = re.search(r"Video call upload throughput:\s*([0-9.]+)\s*Mbps", text)
    vc_tx_match = re.search(r"Video call uplink TX \(([^/]+)/([^)]+)\):\s*([0-9.]+)\s*MB\s*/\s*([0-9.]+)\s*MB", text)
    vc_loss_match = re.search(r"Video call packet loss:\s*([0-9.]+)\s*%", text)
    vc_gap_match = re.search(r"Video call max packet gap:\s*([0-9.]+)\s*ms", text)
    vc_jit_match = re.search(r"Video call avg jitter:\s*([0-9.]+)\s*ms", text)

    clean_text = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r", "\n")
    validation, marker, acl_text = clean_text.partition("*** Running ACL tests")
    if not marker:
        raise ValueError("Missing ACL test section")
    test_matches = re.findall(r"(?m)^\[(PASS|FAIL|ERROR)\] +([^\n]+)", acl_text)
    tests = [{"status": status, "name": name.strip()} for status, name in test_matches]

    passed = sum(t["status"] == "PASS" for t in tests)
    total = len(tests)
    summary = re.search(r"Passed:\s*(\d+)/(\d+)", acl_text)
    if not tests or not summary or (passed, total) != tuple(map(int, summary.groups())):
        raise ValueError("Missing or inconsistent ACL results")

    backup_match = re.search(r"Backup mode\s*:\s*(\S+)", text)
    hv_match = re.search(r"Hypervisors\s*:\s*(\d+)", text)
    ep_match = re.search(r"Endpoints\s*:\s*(\d+)", text)
    pol_match = re.search(r"Policies\s*:\s*(\d+)", text)

    return {
        "mode": mode,
        "validation": "PASS" if "[PASS] C2/" in validation else "NOT VERIFIED",
        "timing": "client" if "IPv4 TCP response time:" in text else "legacy",
        "backup_mode": backup_match.group(1) if backup_match else "unknown",
        "hypervisors": int(hv_match.group(1)) if hv_match else None,
        "endpoints": int(ep_match.group(1)) if ep_match else None,
        "policies": int(pol_match.group(1)) if pol_match else None,
        "install_ms": float(install_match.group(1)),
        "rtt_ms": float(rtt_v4_match.group(1)),
        "throughput_mbps": float(tp_v4_match.group(1)),
        "rtt_v6_ms": float(rtt_v6_match.group(1)) if rtt_v6_match else None,
        "throughput_v6_mbps": float(tp_v6_match.group(1)) if tp_v6_match else None,
        "vc_upload_mbps": float(vc_up_match.group(1)) if vc_up_match else None,
        "vc_uplink_names": (vc_tx_match.group(1).strip(), vc_tx_match.group(2).strip()) if vc_tx_match else None,
        "vc_uplink1_mb": float(vc_tx_match.group(3)) if vc_tx_match else None,
        "vc_uplink2_mb": float(vc_tx_match.group(4)) if vc_tx_match else None,
        "vc_loss_pct": float(vc_loss_match.group(1)) if vc_loss_match else None,
        "vc_max_gap_ms": float(vc_gap_match.group(1)) if vc_gap_match else None,
        "vc_avg_jitter_ms": float(vc_jit_match.group(1)) if vc_jit_match else None,
        "passed": passed,
        "total": total,
        "tests": tests,
    }


def normalize_json_record(raw: dict[str, Any], mode_hint: str) -> dict[str, Any]:
    """Normalize JSON evidence keys into a standard dictionary."""
    data = raw.get(mode_hint, raw)

    def pick(keys: list[str], default: Any = None) -> Any:
        for k in keys:
            if k in data and data[k] is not None:
                return data[k]
        return default

    install_ms = pick(["install_ms", "acl_install_ms", "acl_installation_time_ms", "installation_time_ms"])
    rtt_ms = pick(["rtt_ms", "avg_rtt_ms", "average_tcp_rtt_ms", "round_trip_time_ms"])
    tp_mbps = pick(["throughput_mbps", "tcp_throughput_mbps", "throughput"])
    rtt_v6_ms = pick(["rtt_v6_ms", "ipv6_rtt_ms"])
    tp_v6_mbps = pick(["throughput_v6_mbps", "ipv6_throughput_mbps"])

    if install_ms is None or rtt_ms is None or tp_mbps is None:
        raise ValueError(
            f"JSON evidence for '{mode_hint}' is missing one of: install_ms, rtt_ms, throughput_mbps."
        )

    raw_tests = pick(["tests", "acl_tests", "results"], [])
    tests: list[dict[str, str]] = []
    for item in raw_tests:
        if isinstance(item, dict):
            if "is valid (with C1/" in str(item.get("name", "")):
                continue
            name = str(item.get("name") or item.get("test") or "Unnamed test")
            if item.get("status"):
                status = str(item["status"]).upper()
            elif isinstance(item.get("passed"), bool):
                status = "PASS" if item["passed"] else "FAIL"
            else:
                status = "NOT VERIFIED"
            tests.append({"name": name, "status": status})

    passed = sum(t["status"] == "PASS" for t in tests)
    total = len(tests)
    if not tests or pick(["total"], total) != total:
        raise ValueError("Missing ACL test results")

    return {
        "mode": data.get("mode", mode_hint),
        "validation": str(data.get("validation", "NOT VERIFIED")),
        "timing": data.get("timing", "legacy"),
        "rounds": data.get("rounds", 1),
        "backup_mode": str(pick(["backup_mode", "backup"], "unknown")),
        "hypervisors": pick(["hypervisors"]),
        "endpoints": pick(["endpoints"]),
        "policies": pick(["policies"]),
        "install_ms": float(install_ms),
        "rtt_ms": float(rtt_ms),
        "throughput_mbps": float(tp_mbps),
        "rtt_v6_ms": float(rtt_v6_ms) if rtt_v6_ms is not None else None,
        "throughput_v6_mbps": float(tp_v6_mbps) if tp_v6_mbps is not None else None,
        "vc_upload_mbps": pick(["vc_upload_mbps"]),
        "vc_uplink_names": pick(["vc_uplink_names"]),
        "vc_uplink1_mb": pick(["vc_uplink1_mb"]),
        "vc_uplink2_mb": pick(["vc_uplink2_mb"]),
        "vc_loss_pct": pick(["vc_loss_pct"]),
        "vc_max_gap_ms": pick(["vc_max_gap_ms"]),
        "vc_avg_jitter_ms": pick(["vc_avg_jitter_ms"]),
        "passed": passed,
        "total": total,
        "tests": tests,
    }


def load_evidence_file(path: Path, mode_hint: str) -> dict[str, Any]:
    """Load either a JSON evidence file or a raw terminal output log."""
    content = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        return normalize_json_record(json.loads(content), mode_hint)
    return parse_log_text(content, mode_hint=mode_hint)


def run_acl_benchmark(mode: str, backup: str, log_path: Path) -> tuple[dict[str, Any], Path]:
    """Execute build_network.py for a given ACL mode, save raw log, and parse results."""

    cmd = [
        sys.executable,
        "-B", "-u",
        str(BUILD_SCRIPT),
        "--backup",
        backup,
        "--acl",
        mode,
        "--no-cli",
    ]
    print(f"\n=== Running {mode.upper()} ACL benchmark ===")
    print("Command:", " ".join(cmd))

    with log_path.open("x", encoding="utf-8") as log:
        ret = subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT)
    if ret:
        print(f"[ERROR] {mode} exited with code {ret}. See {log_path}", file=sys.stderr)
        raise SystemExit(1 if ret == 1 else 2)
    record = load_evidence_file(log_path, mode)
    return record, log_path


METRICS = ("install_ms", "rtt_ms", "rtt_v6_ms", "throughput_mbps", "throughput_v6_mbps")
OPTIONAL_VC_METRICS = ("vc_upload_mbps", "vc_uplink1_mb", "vc_uplink2_mb", "vc_loss_pct", "vc_max_gap_ms", "vc_avg_jitter_ms")


def benchmark_rounds(directory, backup):
    """Alternate which mode runs first. Save all raw data before summarising."""
    runs = {"static": [], "openflow": []}
    reference = None
    for number in range(1, 6):
        modes = ("static", "openflow") if number % 2 else ("openflow", "static")
        for mode in modes:
            path = directory / f"{mode}-{number}.log"
            print(f"Round {number}/5. Log {path}", flush=True)
            record, _ = run_acl_benchmark(mode, backup, path)
            if (record["mode"] != mode or record["backup_mode"] != backup
                    or record["validation"] != "PASS" or record["timing"] != "client"
                    or record["passed"] != record["total"] or not record["tests"]):
                raise ValueError(f"Unverified run in {path}")
            if any(not record[k] or not math.isfinite(record[k]) or record[k] < 0 for k in METRICS):
                raise ValueError(f"Incomplete measurements in {path}")
            conditions = (record["hypervisors"], record["endpoints"], record["policies"],
                          [case["name"] for case in record["tests"]])
            if None in conditions or (reference is not None and reference != conditions):
                raise ValueError(f"Test conditions changed in {path}")
            reference = conditions
            runs[mode].append(record)

    summary = {}
    for mode, records in runs.items():
        summary[mode] = dict(records[0], rounds=len(records), runs=records)
        for metric in METRICS:
            summary[mode][metric] = median(record[metric] for record in records)
        for metric in OPTIONAL_VC_METRICS:
            vals = [r[metric] for r in records if r.get(metric) is not None]
            if vals:
                summary[mode][metric] = median(vals)
    return summary


def find_default_file(mode: str) -> Path | None:
    """Look for standard evidence filenames in C3/evidence/ or C3/."""
    candidates = [
        EVIDENCE_DIR / "acl_evidence.json",
        EVIDENCE_DIR / f"{mode}.json",
        EVIDENCE_DIR / f"{mode}.log",
        EVIDENCE_DIR / f"{mode}.txt",
        BASE_DIR / f"{mode}.json",
        BASE_DIR / f"{mode}.log",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def publish_evidence(pending: Path, summary: dict) -> None:
    """Publish a complete run. Keep previous files together in one ZIP."""
    combined = pending / "acl_evidence.json"
    combined.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    files = sorted(pending.glob("*.log")) + [combined]
    previous = [EVIDENCE_DIR / path.name for path in files if (EVIDENCE_DIR / path.name).exists()]
    if previous:
        archive = EVIDENCE_DIR / datetime.now().strftime("previous-%Y%m%d-%H%M%S-%f.zip")
        with ZipFile(archive, "x", compression=ZIP_DEFLATED) as backup:
            for path in previous:
                backup.write(path, path.name)
        print(f"Previous evidence saved to {archive}")
    for path in files:
        path.replace(EVIDENCE_DIR / path.name)
    pending.rmdir()
    print(f"[OK] Saved logs and measurements in {EVIDENCE_DIR}")


def classify_scope(test_name: str) -> tuple[str, str]:
    """Infer tenant scope and protocol/rule category from the test label."""
    lower = test_name.lower()
    proto = "IPv6" if "ipv6" in lower else ("IPv4" if "ipv4" in lower else "Dual-Stack")

    if "to building" in lower or "->" in lower:
        return "Cross-Tenant", f"{proto} · Isolation"
    if lower.startswith("startup"):
        cat = "Video Call (UDP 5004)" if "5004" in lower else "Port Policy"
        return "Startup (VNI 100)", f"{proto} · {cat}"
    if lower.startswith("research"):
        return "Research (VNI 200)", f"{proto} · Port Policy"
    if lower.startswith("building"):
        return "Building Systems (VNI 999)", f"{proto} · Port Policy"
    return "General", f"{proto} · ACL Check"


def build_test_rows(st_tests: list[dict[str, str]], of_tests: list[dict[str, str]]) -> str:
    """Merge Static and OpenFlow test results into HTML table rows."""
    of_lookup = {t["name"]: t["status"] for t in of_tests}
    st_lookup = {t["name"]: t["status"] for t in st_tests}

    ordered_names = [t["name"] for t in st_tests]
    for t in of_tests:
        if t["name"] not in ordered_names:
            ordered_names.append(t["name"])

    rows: list[str] = []
    for name in ordered_names:
        scope, category = classify_scope(name)
        st_status = st_lookup.get(name, "N/A")
        of_status = of_lookup.get(name, "N/A")

        st_cls = "pass" if st_status == "PASS" else "fail"
        of_cls = "pass" if of_status == "PASS" else "fail"

        rows.append(
            f"""
            <tr>
              <td>{html.escape(name)}</td>
              <td><span class="tag">{html.escape(scope)}</span></td>
              <td>{html.escape(category)}</td>
              <td><span class="badge {st_cls}">{html.escape(st_status)}</span></td>
              <td><span class="badge {of_cls}">{html.escape(of_status)}</span></td>
            </tr>
            """
        )
    return "\n".join(rows)


def build_video_call_block(st: dict[str, Any], of: dict[str, Any]) -> str:
    """Build an HTML card comparing UDP 5004 video call performance under load if present."""
    if st.get("vc_upload_mbps") is None and of.get("vc_upload_mbps") is None:
        return ""

    def fmt(rec: dict[str, Any], key: str, unit: str) -> str:
        val = rec.get(key)
        return f"{val:.2f} {unit}" if val is not None else "N/A"

    def fmt_tx(rec: dict[str, Any]) -> str:
        u1, u2 = rec.get("vc_uplink1_mb"), rec.get("vc_uplink2_mb")
        names = rec.get("vc_uplink_names") or ("hv1-sw1", "hv1-sw2")
        if u1 is None or u2 is None:
            return "N/A"
        return f"{names[0]}: {u1:.2f} MB &middot; {names[1]}: {u2:.2f} MB"

    return f"""
      <div class="table-wrap" style="margin-top: 1.15rem;">
        <table>
          <thead>
            <tr>
              <th>UDP 5004 Video Call Under Simultaneous TCP Uploads</th>
              <th>Static (nftables)</th>
              <th>OpenFlow 1.3 (OVS)</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Simultaneous Upload Throughput</strong></td>
              <td>{fmt(st, "vc_upload_mbps", "Mbps")}</td>
              <td>{fmt(of, "vc_upload_mbps", "Mbps")}</td>
            </tr>
            <tr>
              <td><strong>Underlay Uplink TX Counters</strong></td>
              <td>{fmt_tx(st)}</td>
              <td>{fmt_tx(of)}</td>
            </tr>
            <tr>
              <td><strong>UDP 5004 Packet Loss</strong></td>
              <td>{fmt(st, "vc_loss_pct", "%")}</td>
              <td>{fmt(of, "vc_loss_pct", "%")}</td>
            </tr>
            <tr>
              <td><strong>Max Inter-Packet Gap</strong> (20 ms target)</td>
              <td>{fmt(st, "vc_max_gap_ms", "ms")}</td>
              <td>{fmt(of, "vc_max_gap_ms", "ms")}</td>
            </tr>
            <tr>
              <td><strong>Average Jitter</strong></td>
              <td>{fmt(st, "vc_avg_jitter_ms", "ms")}</td>
              <td>{fmt(of, "vc_avg_jitter_ms", "ms")}</td>
            </tr>
          </tbody>
        </table>
      </div>
    """


def bar_width(value: float, max_val: float) -> float:
    if max_val <= 0:
        return 0.0
    return min(100.0, round((value / max_val) * 100, 1))


def generate_html(
    st: dict[str, Any],
    of: dict[str, Any],
    st_source: str,
    of_source: str,
) -> str:
    max_install = max(st["install_ms"], of["install_ms"])

    for record in (st, of):
        if any(not isinstance(record[k], int) for k in ("hypervisors", "endpoints", "policies")):
            raise ValueError("Missing topology information")
        if any(record[k] is None or not math.isfinite(record[k]) or record[k] <= 0 for k in METRICS):
            raise ValueError("Cannot compare missing or invalid dual-stack measurements")
    if st["timing"] != of["timing"] or st.get("rounds", 1) != of.get("rounds", 1):
        raise ValueError("Incompatible timing methods or round counts")
    timing = ("Historical timing includes client startup. Legacy blocked tests did not distinguish client errors." if st["timing"] == "legacy"
              else "Response time covers TCP connect through reply, excluding client startup.")
    rounds = st.get("rounds", 1)
    timing += f" Median of {rounds} runs per mode." if rounds > 1 else " Single run per mode."
    st_rtt_v6 = st["rtt_v6_ms"]
    of_rtt_v6 = of["rtt_v6_ms"]
    max_rtt = max(st["rtt_ms"], of["rtt_ms"], st_rtt_v6, of_rtt_v6)

    st_tp_v6 = st["throughput_v6_mbps"]
    of_tp_v6 = of["throughput_v6_mbps"]
    max_tp = max(st["throughput_mbps"], of["throughput_mbps"], st_tp_v6, of_tp_v6)

    test_rows = build_test_rows(st["tests"], of["tests"])
    video_call_block = build_video_call_block(st, of)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    of_install_sec = of["install_ms"] / 1000.0

    template = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Teras Hub C3 — Static vs OpenFlow ACL Report (Dual-Stack)</title>
  <style>
    :root {
      --bg: #ffffff;
      --section-bg: #f8fafc;
      --card-bg: #ffffff;
      --border: #e2e8f0;
      --text: #0f172a;
      --text-secondary: #334155;
      --muted: #64748b;
      --static-color: #2563eb;
      --openflow-color: #0d9488;
      --green: #059669;
      --green-soft: #ecfdf5;
      --green-border: #10b981;
      --red: #dc2626;
      --amber: #d97706;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }

    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
      padding: 1.5rem 1.25rem 4rem;
    }

    .container {
      max-width: 1080px;
      margin: 0 auto;
    }

    /* Site pill-bar navigation */
    .site-nav {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.45rem;
      background: var(--section-bg);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 0.4rem 0.55rem;
      margin-bottom: 1.25rem;
    }

    .site-nav a {
      text-decoration: none;
      color: var(--text-secondary);
      font-size: 0.85rem;
      font-weight: 600;
      padding: 0.35rem 0.9rem;
      border-radius: 999px;
      transition: background 0.15s ease, color 0.15s ease;
    }

    .site-nav a:hover {
      background: #e2e8f0;
      color: var(--text);
    }

    .site-nav a.active {
      background: var(--static-color);
      color: #ffffff;
    }

    header {
      background: var(--section-bg);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 1.85rem;
      margin-bottom: 1.75rem;
    }

    .eyebrow {
      font-size: 0.78rem;
      letter-spacing: 0.07em;
      text-transform: uppercase;
      color: var(--static-color);
      font-weight: 700;
      margin-bottom: 0.4rem;
    }

    h1 {
      font-size: 1.85rem;
      color: var(--text);
      margin-bottom: 0.45rem;
    }

    .subtitle {
      color: var(--text-secondary);
      max-width: 820px;
      font-size: 0.96rem;
    }

    .pill-row {
      display: flex;
      flex-wrap: wrap;
      gap: 0.55rem;
      margin-top: 1.15rem;
    }

    .pill {
      background: #eff6ff;
      border: 1px solid #bfdbfe;
      color: #1e40af;
      padding: 0.28rem 0.72rem;
      border-radius: 999px;
      font-size: 0.83rem;
      font-weight: 600;
    }

    .evidence-bar {
      margin-top: 1rem;
      padding-top: 0.85rem;
      border-top: 1px solid var(--border);
      font-size: 0.82rem;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 0.5rem;
    }

    section {
      background: var(--section-bg);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 1.65rem;
      margin-bottom: 1.65rem;
    }

    h2 {
      font-size: 1.28rem;
      color: var(--text);
      margin-bottom: 0.35rem;
    }

    .section-desc {
      color: var(--text-secondary);
      font-size: 0.94rem;
      margin-bottom: 1.2rem;
    }

    /* Topology SVG container */
    .topo-wrap {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1rem;
      overflow-x: auto;
    }

    .topo-wrap svg {
      width: 100%;
      min-width: 760px;
      height: auto;
      display: block;
    }

    .legend {
      display: flex;
      flex-wrap: wrap;
      gap: 0.75rem 1.25rem;
      margin-top: 0.9rem;
      font-size: 0.85rem;
      color: var(--text-secondary);
    }

    .legend-item {
      display: flex;
      align-items: center;
      gap: 0.42rem;
    }

    .dot {
      width: 11px;
      height: 11px;
      border-radius: 50%;
      display: inline-block;
    }

    /* Metric cards & charts */
    .charts-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
      gap: 1rem;
    }

    .chart-card {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1.15rem;
    }

    .chart-title {
      font-weight: 700;
      font-size: 0.96rem;
      color: var(--text);
      margin-bottom: 0.15rem;
    }

    .chart-hint {
      font-size: 0.8rem;
      color: var(--muted);
      margin-bottom: 0.95rem;
    }

    .bar-group { margin-bottom: 0.75rem; }
    .bar-group:last-child { margin-bottom: 0; }

    .bar-label {
      display: flex;
      justify-content: space-between;
      font-size: 0.84rem;
      color: var(--text-secondary);
      margin-bottom: 0.25rem;
    }

    .bar-track {
      background: #e2e8f0;
      border-radius: 8px;
      height: 12px;
      overflow: hidden;
    }

    .bar-fill {
      height: 100%;
      border-radius: 8px;
    }

    .fill-static { background: var(--static-color); }
    .fill-openflow { background: var(--openflow-color); }

    /* Interpretation of measurements */
    .verdict-section {
      background: var(--green-soft);
      border: 2px solid var(--green-border);
    }

    .verdict-banner {
      display: inline-block;
      background: var(--green);
      color: #ffffff;
      font-weight: 800;
      font-size: 0.78rem;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      padding: 0.25rem 0.72rem;
      border-radius: 999px;
      margin-bottom: 0.7rem;
    }

    .verdict-lead {
      color: #064e3b;
      font-size: 0.97rem;
      margin-bottom: 1.2rem;
    }

    .reasons-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 0.95rem;
    }

    .reason-card {
      background: var(--card-bg);
      border: 1px solid #a7f3d0;
      border-radius: 12px;
      padding: 1.1rem;
    }

    .reason-card h3 {
      font-size: 0.98rem;
      color: #065f46;
      margin-bottom: 0.4rem;
    }

    .reason-card p {
      font-size: 0.9rem;
      color: var(--text-secondary);
    }

    /* Priority ladder visual */
    .ladder-title {
      margin-top: 1.4rem;
      margin-bottom: 0.75rem;
      font-size: 0.98rem;
      color: #064e3b;
    }

    .ladder {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(205px, 1fr));
      gap: 0.8rem;
    }

    .rung {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-left: 4px solid var(--static-color);
      border-radius: 10px;
      padding: 0.85rem;
    }

    .rung.block { border-left-color: var(--red); }
    .rung.allow { border-left-color: var(--green); }
    .rung.default { border-left-color: var(--amber); }

    .rung .prio {
      font-size: 0.75rem;
      font-weight: 800;
      text-transform: uppercase;
      color: var(--muted);
    }

    .rung .rule-name {
      font-weight: 700;
      color: var(--text);
      margin: 0.18rem 0;
    }

    .rung .rule-detail {
      font-size: 0.84rem;
      color: var(--text-secondary);
    }

    /* Tables */
    .table-wrap {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow-x: auto;
    }

    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.91rem;
    }

    th, td {
      text-align: left;
      padding: 0.72rem 0.9rem;
      border-bottom: 1px solid var(--border);
    }

    th {
      background: #f1f5f9;
      color: var(--text-secondary);
      font-size: 0.78rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }

    tr:last-child td { border-bottom: none; }

    .badge {
      display: inline-block;
      padding: 0.18rem 0.55rem;
      border-radius: 6px;
      font-weight: 700;
      font-size: 0.78rem;
    }

    .badge.pass {
      background: #dcfce7;
      color: #166534;
    }

    .badge.fail {
      background: #fee2e2;
      color: #991b1b;
    }

    .tag {
      background: #f1f5f9;
      color: var(--text-secondary);
      border: 1px solid var(--border);
      padding: 0.16rem 0.5rem;
      border-radius: 6px;
      font-size: 0.8rem;
    }

    footer {
      text-align: center;
      color: var(--muted);
      font-size: 0.83rem;
      margin-top: 1rem;
    }
  </style>
</head>
<body>
  <div class="container">

    <nav class="site-nav" aria-label="Project sections">
      <a href="../index.html">Home</a>
      <a href="../c1/index.html">C1</a>
      <a href="../c2/index.html">C2</a>
      <a href="../c3/index.html" class="active">C3</a>
      <a href="../c4/index.html">C4</a>
      <a href="../c5/index.html">C5</a>
      <a href="../c6/index.html">C6</a>
    </nav>

    <header>
      <div class="eyebrow">C3 &mdash; One Job, Two Ways (Dual-Stack Access Control)</div>
      <h1>Teras Hub Network: Static vs. OpenFlow 1.3 ACL</h1>
      <p class="subtitle">
        Dual-stack (IPv4 + IPv6) access control across Teras Hub's three isolated tenants &mdash; including Startup and Research
        sharing overlapping subnets (<code>10.83.10.0/24</code> &amp; <code>fd00:4883:10::/64</code>) while keeping Building Systems
        (<code>10.83.99.0/24</code> &amp; <code>fd00:4883:99::/64</code>) on their own overlay.
      </p>
      <div class="pill-row">
        <span class="pill">Underlay: __BACKUP_MODE__ (sw1 + sw2)</span>
        <span class="pill">Overlay: Dual-Stack VXLAN (VNI 100 / 200 / 999)</span>
        <span class="pill">__HV_COUNT__ Hypervisors &middot; __EP_COUNT__ Endpoints &middot; __POL_COUNT__ Policies</span>
        <span class="pill">Verification: __ST_PASS__/__ST_TOTAL__ Static &middot; __OF_PASS__/__OF_TOTAL__ OpenFlow</span>
      </div>
      <div class="evidence-bar">
        <span><strong>Evidence:</strong> Static = <code>__ST_SOURCE__</code> &bull; OpenFlow = <code>__OF_SOURCE__</code></span>
        <span><strong>Generated:</strong> __GENERATED_AT__</span>
      </div>
    </header>

    <!-- 1. TOPOLOGY -->
    <section>
      <h2>1. Dual-Stack Network Topology</h2>
      <p class="section-desc">
        This diagram shows the default active-backup bond configuration.
        Separate VXLAN tunnels isolate Startup and Research even though both use identical IPv4 and IPv6 addresses.
      </p>

      <div class="topo-wrap">
        <svg viewBox="0 0 980 442" xmlns="http://www.w3.org/2000/svg" font-family="-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif">
          <rect x="260" y="16" width="160" height="50" rx="9" fill="#eff6ff" stroke="#2563eb" stroke-width="2"/>
          <text x="340" y="39" fill="#1e3a8a" font-size="14" font-weight="700" text-anchor="middle">sw1 (Primary)</text>
          <text x="340" y="55" fill="#3b82f6" font-size="11" text-anchor="middle">Underlay Switch</text>

          <rect x="560" y="16" width="160" height="50" rx="9" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.8" stroke-dasharray="5,4"/>
          <text x="640" y="39" fill="#334155" font-size="14" font-weight="700" text-anchor="middle">sw2 (Backup)</text>
          <text x="640" y="55" fill="#64748b" font-size="11" text-anchor="middle">Failover Switch</text>

          <line x1="300" y1="66" x2="175" y2="138" stroke="#2563eb" stroke-width="2.2"/>
          <line x1="590" y1="66" x2="195" y2="138" stroke="#94a3b8" stroke-width="1.6" stroke-dasharray="6,4"/>
          <line x1="360" y1="66" x2="480" y2="138" stroke="#2563eb" stroke-width="2.2"/>
          <line x1="620" y1="66" x2="500" y2="138" stroke="#94a3b8" stroke-width="1.6" stroke-dasharray="6,4"/>
          <line x1="400" y1="66" x2="785" y2="138" stroke="#2563eb" stroke-width="2.2"/>
          <line x1="680" y1="66" x2="805" y2="138" stroke="#94a3b8" stroke-width="1.6" stroke-dasharray="6,4"/>

          <rect x="40" y="138" width="275" height="106" rx="11" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.8"/>
          <text x="177" y="161" fill="#0f172a" font-size="14" font-weight="700" text-anchor="middle">hv1 &middot; bond0 (10.83.0.1)</text>
          <rect x="55" y="174" width="76" height="54" rx="7" fill="#eff6ff" stroke="#2563eb" stroke-width="1.5"/>
          <text x="93" y="197" fill="#1e3a8a" font-size="12" font-weight="700" text-anchor="middle">br100</text>
          <text x="93" y="214" fill="#2563eb" font-size="10" text-anchor="middle">VNI 100</text>

          <rect x="139" y="174" width="76" height="54" rx="7" fill="#f5f3ff" stroke="#7c3aed" stroke-width="1.5"/>
          <text x="177" y="197" fill="#4c1d95" font-size="12" font-weight="700" text-anchor="middle">br200</text>
          <text x="177" y="214" fill="#7c3aed" font-size="10" text-anchor="middle">VNI 200</text>

          <rect x="223" y="174" width="78" height="54" rx="7" fill="#fef2f2" stroke="#dc2626" stroke-width="1.5"/>
          <text x="262" y="197" fill="#7f1d1d" font-size="12" font-weight="700" text-anchor="middle">br999</text>
          <text x="262" y="214" fill="#dc2626" font-size="10" text-anchor="middle">VNI 999</text>

          <rect x="380" y="138" width="220" height="106" rx="11" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.8"/>
          <text x="490" y="161" fill="#0f172a" font-size="14" font-weight="700" text-anchor="middle">hv2 &middot; bond0 (10.83.0.2)</text>
          <rect x="402" y="174" width="82" height="54" rx="7" fill="#eff6ff" stroke="#2563eb" stroke-width="1.5"/>
          <text x="443" y="197" fill="#1e3a8a" font-size="12" font-weight="700" text-anchor="middle">br100</text>
          <text x="443" y="214" fill="#2563eb" font-size="10" text-anchor="middle">VNI 100</text>

          <rect x="498" y="174" width="82" height="54" rx="7" fill="#f5f3ff" stroke="#7c3aed" stroke-width="1.5"/>
          <text x="539" y="197" fill="#4c1d95" font-size="12" font-weight="700" text-anchor="middle">br200</text>
          <text x="539" y="214" fill="#7c3aed" font-size="10" text-anchor="middle">VNI 200</text>

          <rect x="695" y="138" width="215" height="106" rx="11" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.8"/>
          <text x="802" y="161" fill="#0f172a" font-size="14" font-weight="700" text-anchor="middle">hv3 &middot; bond0 (10.83.0.3)</text>
          <rect x="752" y="174" width="100" height="54" rx="7" fill="#fef2f2" stroke="#dc2626" stroke-width="1.5"/>
          <text x="802" y="197" fill="#7f1d1d" font-size="12" font-weight="700" text-anchor="middle">br999</text>
          <text x="802" y="214" fill="#dc2626" font-size="10" text-anchor="middle">VNI 999</text>

          <path d="M 93 228 C 93 276, 443 276, 443 228" fill="none" stroke="#2563eb" stroke-width="1.8" stroke-dasharray="4,3"/>
          <path d="M 177 228 C 177 290, 539 290, 539 228" fill="none" stroke="#7c3aed" stroke-width="1.8" stroke-dasharray="4,3"/>
          <path d="M 262 228 C 262 308, 802 308, 802 228" fill="none" stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4,3"/>

          <line x1="93" y1="228" x2="93" y2="332" stroke="#2563eb" stroke-width="1.8"/>
          <line x1="177" y1="228" x2="177" y2="332" stroke="#7c3aed" stroke-width="1.8"/>
          <line x1="262" y1="228" x2="262" y2="332" stroke="#dc2626" stroke-width="1.8"/>
          <line x1="443" y1="228" x2="443" y2="332" stroke="#2563eb" stroke-width="1.8"/>
          <line x1="539" y1="228" x2="539" y2="332" stroke="#7c3aed" stroke-width="1.8"/>
          <line x1="802" y1="228" x2="802" y2="332" stroke="#dc2626" stroke-width="1.8"/>

          <rect x="44" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#2563eb" stroke-width="1.8"/>
          <text x="93" y="352" fill="#1e3a8a" font-size="13" font-weight="700" text-anchor="middle">st1</text>
          <text x="93" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.10.1</text>
          <text x="93" y="384" fill="#2563eb" font-size="9.5" text-anchor="middle">fd00:4883:10::1</text>
          <text x="93" y="407" fill="#64748b" font-size="9.5" text-anchor="middle">TCP 443 · UDP 5004</text>

          <rect x="148" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#7c3aed" stroke-width="1.8"/>
          <text x="197" y="352" fill="#4c1d95" font-size="13" font-weight="700" text-anchor="middle">rs1</text>
          <text x="197" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.10.1</text>
          <text x="197" y="384" fill="#7c3aed" font-size="9.5" text-anchor="middle">fd00:4883:10::1</text>
          <text x="197" y="407" fill="#64748b" font-size="10" text-anchor="middle">TCP 22 only</text>

          <rect x="252" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#dc2626" stroke-width="1.8"/>
          <text x="301" y="352" fill="#7f1d1d" font-size="13" font-weight="700" text-anchor="middle">cam1</text>
          <text x="301" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.99.1</text>
          <text x="301" y="384" fill="#dc2626" font-size="9.5" text-anchor="middle">fd00:4883:99::1</text>
          <text x="301" y="407" fill="#64748b" font-size="10" text-anchor="middle">UDP 514 only</text>

          <rect x="394" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#2563eb" stroke-width="1.8"/>
          <text x="443" y="352" fill="#1e3a8a" font-size="13" font-weight="700" text-anchor="middle">st2</text>
          <text x="443" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.10.2</text>
          <text x="443" y="384" fill="#2563eb" font-size="9.5" text-anchor="middle">fd00:4883:10::2</text>
          <text x="443" y="407" fill="#64748b" font-size="9.5" text-anchor="middle">TCP 443 · UDP 5004</text>

          <rect x="502" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#7c3aed" stroke-width="1.8"/>
          <text x="551" y="352" fill="#4c1d95" font-size="13" font-weight="700" text-anchor="middle">rs2</text>
          <text x="551" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.10.2</text>
          <text x="551" y="384" fill="#7c3aed" font-size="9.5" text-anchor="middle">fd00:4883:10::2</text>
          <text x="551" y="407" fill="#64748b" font-size="10" text-anchor="middle">TCP 22 only</text>

          <rect x="753" y="332" width="98" height="90" rx="8" fill="#ffffff" stroke="#dc2626" stroke-width="1.8"/>
          <text x="802" y="352" fill="#7f1d1d" font-size="13" font-weight="700" text-anchor="middle">cctv1</text>
          <text x="802" y="369" fill="#334155" font-size="10" text-anchor="middle">10.83.99.2</text>
          <text x="802" y="384" fill="#dc2626" font-size="9.5" text-anchor="middle">fd00:4883:99::2</text>
          <text x="802" y="407" fill="#64748b" font-size="10" text-anchor="middle">UDP 514 only</text>
        </svg>
      </div>

      <div class="legend">
        <div class="legend-item"><span class="dot" style="background:#2563eb"></span>Startup Tenant (VNI 100 &middot; 10.83.10.0/24 &amp; fd00:4883:10::/64)</div>
        <div class="legend-item"><span class="dot" style="background:#7c3aed"></span>Research Tenant (VNI 200 &middot; 10.83.10.0/24 &amp; fd00:4883:10::/64 &mdash; overlapping ranges)</div>
        <div class="legend-item"><span class="dot" style="background:#dc2626"></span>Building Systems (VNI 999 &middot; 10.83.99.0/24 &amp; fd00:4883:99::/64 &mdash; strictly isolated)</div>
      </div>
    </section>

    <!-- 2. PERFORMANCE MEASUREMENTS -->
    <section>
      <h2>2. Performance Measurements (IPv4 &amp; IPv6)</h2>
      <p class="section-desc">
        __TIMING__ Static <code>nftables</code> runs in the Linux kernel, while OpenFlow ran in userspace software mode (<code>netdev</code>).
      </p>

      <div class="charts-grid">
        <div class="chart-card">
          <div class="chart-title">ACL Installation Time</div>
          <div class="chart-hint">Lower is faster (one-time setup cost)</div>

          <div class="bar-group">
            <div class="bar-label"><span>Static (nftables)</span><strong>__ST_INSTALL__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-static" style="width:__W_ST_INSTALL__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>OpenFlow 1.3 (OVS)</span><strong>__OF_INSTALL__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-openflow" style="width:__W_OF_INSTALL__%"></div></div>
          </div>
        </div>

        <div class="chart-card">
          <div class="chart-title">TCP response time</div>
          <div class="chart-hint">Lower is more responsive</div>

          <div class="bar-group">
            <div class="bar-label"><span>Static IPv4</span><strong>__ST_RTT__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-static" style="width:__W_ST_RTT__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>Static IPv6</span><strong>__ST_RTT_V6__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-static" style="width:__W_ST_RTT_V6__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>OpenFlow IPv4</span><strong>__OF_RTT__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-openflow" style="width:__W_OF_RTT__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>OpenFlow IPv6</span><strong>__OF_RTT_V6__ ms</strong></div>
            <div class="bar-track"><div class="bar-fill fill-openflow" style="width:__W_OF_RTT_V6__%"></div></div>
          </div>
        </div>

        <div class="chart-card">
          <div class="chart-title">TCP Throughput</div>
          <div class="chart-hint">Higher is faster</div>

          <div class="bar-group">
            <div class="bar-label"><span>Static IPv4</span><strong>__ST_TP__ Mbps</strong></div>
            <div class="bar-track"><div class="bar-fill fill-static" style="width:__W_ST_TP__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>Static IPv6</span><strong>__ST_TP_V6__ Mbps</strong></div>
            <div class="bar-track"><div class="bar-fill fill-static" style="width:__W_ST_TP_V6__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>OpenFlow IPv4</span><strong>__OF_TP__ Mbps</strong></div>
            <div class="bar-track"><div class="bar-fill fill-openflow" style="width:__W_OF_TP__%"></div></div>
          </div>
          <div class="bar-group">
            <div class="bar-label"><span>OpenFlow IPv6</span><strong>__OF_TP_V6__ Mbps</strong></div>
            <div class="bar-track"><div class="bar-fill fill-openflow" style="width:__W_OF_TP_V6__%"></div></div>
          </div>
        </div>
      </div>
      __VIDEO_CALL_BLOCK__
    </section>

    <!-- 3. HIGHLIGHTED RECOMMENDATION -->
    <section class="verdict-section">
      <div class="verdict-banner">Recommended Choice: OpenFlow 1.3 ACL</div>
      <h2>3. Why Pick OpenFlow When Static Was Faster?</h2>
      <p class="verdict-lead">
        Teras Hub's biggest problem is <strong>not</strong> speed &mdash; it is safely handing the network over when their only engineer leaves.
        With dual-stack (IPv4 + IPv6) doubling the number of rules to maintain, OpenFlow makes it much safer for the next person to update policies through code and catch issues early.
      </p>

      <div class="reasons-grid">
        <div class="reason-card">
          <h3>1. High Error Tolerance via Priorities</h3>
          <p>
            Every OpenFlow rule has a priority number. Blocking Building Systems sits at <strong>Priority 300</strong>,
            while tenant allow rules sit at <strong>Priority 200</strong>. Even if the next engineer makes a mistake while
            editing IPv4 or IPv6 tenant rules in code, a Priority 200 rule can never override the Priority 300 protection.
          </p>
        </div>

        <div class="reason-card">
          <h3>2. Centralised Control per Tenant</h3>
          <p>
            Instead of maintaining separate <code>nftables</code> chains on every individual endpoint interface
            (<code>in_st1</code>, <code>in_rs1</code>, etc.) across hypervisors, OpenFlow applies one consistent policy
            on each tenant's virtual bridge (<code>br100</code>, <code>br200</code>) and scales cleanly from a central controller.
          </p>
        </div>

        <div class="reason-card">
          <h3>3. Built-in Warning System</h3>
          <p>
            Teras Hub wants to be warned when something goes wrong. OpenFlow automatically tracks packet and byte counters
            on every rule (such as hits on the Priority 300 IPv4/IPv6 drop rules) and integrates with an SDN controller so alerts
            can fire the moment a tenant tries to reach CCTV or door access.
          </p>
        </div>

        <div class="reason-card">
          <h3>4. Why Speed Is Not the Bottleneck</h3>
          <p>
            OpenFlow measured slower only because Docker/Mininet ran Open vSwitch in userspace (<code>netdev</code>),
            whereas <code>nftables</code> ran in the Linux kernel. Even so, <strong>__OF_TP__ Mbps</strong> (IPv4) and
            <strong>__OF_TP_V6__ Mbps</strong> (IPv6) with a one-time <strong>__OF_INSTALL_SEC__ s</strong> setup is more than enough for HTTPS, video calls, SSH, and CCTV logs.
          </p>
        </div>
      </div>

      <h3 class="ladder-title">How OpenFlow's Priority Safety Ladder Works on Every Tenant Switch (IPv4 + IPv6)</h3>
      <div class="ladder">
        <div class="rung">
          <div class="prio">Priority 400 (Highest)</div>
          <div class="rule-name">Allow ARP &amp; ICMPv6 NDP</div>
          <div class="rule-detail">Permits ARP (IPv4) and ICMPv6 Neighbor Discovery (Types 135/136) so devices inside a tenant resolve MACs.</div>
        </div>
        <div class="rung block">
          <div class="prio">Priority 300 (Hard Guardrail)</div>
          <div class="rule-name">DROP &rarr; Building Systems</div>
          <div class="rule-detail">Always blocks any IPv4 (<code>10.83.99.0/24</code>) or IPv6 (<code>fd00:4883:99::/64</code>) packet targeting CCTV/doors.</div>
        </div>
        <div class="rung allow">
          <div class="prio">Priority 200 (Tenant Policy)</div>
          <div class="rule-name">Allow Approved Port</div>
          <div class="rule-detail">Permits IPv4 &amp; IPv6 on approved ports: Startup TCP 443 &amp; UDP 5004 &bull; Research TCP 22 &bull; Building UDP 514.</div>
        </div>
        <div class="rung default">
          <div class="prio">Priority 10 (Safety Net)</div>
          <div class="rule-name">DROP All Other IPv4/IPv6</div>
          <div class="rule-detail">Any IPv4 or IPv6 packet not explicitly permitted is dropped by default.</div>
        </div>
      </div>
    </section>

    <!-- 4. SIDE-BY-SIDE COMPARISON -->
    <section>
      <h2>4. Side-by-Side Comparison</h2>
      <p class="section-desc">Direct engineering trade-offs between the two dual-stack implementations tested in C3.</p>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Factor</th>
              <th>Static ACL (nftables)</th>
              <th>OpenFlow 1.3 ACL (OVS)</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Where rules live</strong></td>
              <td>Per-interface kernel chains (<code>in_st1</code>, <code>in_rs1</code>, etc.)</td>
              <td>Per-tenant virtual OVS bridge (<code>br100</code>, <code>br200</code>, <code>br999</code>)</td>
            </tr>
            <tr>
              <td><strong>Rule ordering safety</strong></td>
              <td>Top-to-bottom evaluation</td>
              <td>Numeric priority tiers (400 &gt; 300 &gt; 200 &gt; 10)</td>
            </tr>
            <tr>
              <td><strong>ACL install time</strong></td>
              <td>__ST_INSTALL__ ms</td>
              <td>__OF_INSTALL__ ms (~__OF_INSTALL_SEC__ s one-time setup)</td>
            </tr>
            <tr>
              <td><strong>IPv4 TCP response / Throughput</strong></td>
              <td>__ST_RTT__ ms / __ST_TP__ Mbps (kernel datapath)</td>
              <td>__OF_RTT__ ms / __OF_TP__ Mbps (userspace <code>netdev</code> in lab)</td>
            </tr>
            <tr>
              <td><strong>IPv6 TCP response / Throughput</strong></td>
              <td>__ST_RTT_V6__ ms / __ST_TP_V6__ Mbps (kernel datapath)</td>
              <td>__OF_RTT_V6__ ms / __OF_TP_V6__ Mbps (userspace <code>netdev</code> in lab)</td>
            </tr>
            <tr>
              <td><strong>Adding new tenants / hosts</strong></td>
              <td>Must wire up a new ingress chain for every endpoint interface</td>
              <td>Same bridge policy covers new ports on that tenant automatically</td>
            </tr>
            <tr>
              <td><strong>Counter access</strong></td>
              <td>Manual per-interface <code>nft</code> counter scraping</td>
              <td>Built-in per-flow counters (<code>ovs-ofctl dump-flows</code>)</td>
            </tr>
            <tr>
              <td><strong>Security tests passed</strong></td>
              <td><span class="badge">__ST_PASS__ / __ST_TOTAL__</span></td>
              <td><span class="badge">__OF_PASS__ / __OF_TOTAL__</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 5. ACL TEST VERIFICATION -->
    <section>
      <h2>5. Security Policy Verification (Dual-Stack Tests)</h2>
      <p class="section-desc">Intent and topology validation is separate. Static __ST_VALIDATION__ &middot; OpenFlow __OF_VALIDATION__.</p>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Test Case</th>
              <th>Scope</th>
              <th>Category</th>
              <th>Static (nftables)</th>
              <th>OpenFlow 1.3</th>
            </tr>
          </thead>
          <tbody>
            __TEST_ROWS__
          </tbody>
        </table>
      </div>
    </section>

    <footer>
      Generated by <code>C3/make_page.py</code> &middot; Teras Hub Cyberjaya Network Project
    </footer>
  </div>
</body>
</html>
"""

    replacements = {
        "__TIMING__": html.escape(timing),
        "__ST_VALIDATION__": html.escape(st["validation"]),
        "__OF_VALIDATION__": html.escape(of["validation"]),
        "__BACKUP_MODE__": html.escape(of["backup_mode"]),
        "__HV_COUNT__": str(of["hypervisors"]),
        "__EP_COUNT__": str(of["endpoints"]),
        "__POL_COUNT__": str(of["policies"]),
        "__ST_SOURCE__": html.escape(st_source),
        "__OF_SOURCE__": html.escape(of_source),
        "__GENERATED_AT__": html.escape(generated_at),
        "__ST_INSTALL__": f"{st['install_ms']:.2f}",
        "__OF_INSTALL__": f"{of['install_ms']:.2f}",
        "__OF_INSTALL_SEC__": f"{of_install_sec:.2f}",
        "__W_ST_INSTALL__": str(bar_width(st["install_ms"], max_install)),
        "__W_OF_INSTALL__": str(bar_width(of["install_ms"], max_install)),
        "__ST_RTT__": f"{st['rtt_ms']:.2f}",
        "__OF_RTT__": f"{of['rtt_ms']:.2f}",
        "__ST_RTT_V6__": f"{st_rtt_v6:.2f}",
        "__OF_RTT_V6__": f"{of_rtt_v6:.2f}",
        "__W_ST_RTT__": str(bar_width(st["rtt_ms"], max_rtt)),
        "__W_OF_RTT__": str(bar_width(of["rtt_ms"], max_rtt)),
        "__W_ST_RTT_V6__": str(bar_width(st_rtt_v6, max_rtt)),
        "__W_OF_RTT_V6__": str(bar_width(of_rtt_v6, max_rtt)),
        "__ST_TP__": f"{st['throughput_mbps']:.2f}",
        "__OF_TP__": f"{of['throughput_mbps']:.2f}",
        "__ST_TP_V6__": f"{st_tp_v6:.2f}",
        "__OF_TP_V6__": f"{of_tp_v6:.2f}",
        "__W_ST_TP__": str(bar_width(st["throughput_mbps"], max_tp)),
        "__W_OF_TP__": str(bar_width(of["throughput_mbps"], max_tp)),
        "__W_ST_TP_V6__": str(bar_width(st_tp_v6, max_tp)),
        "__W_OF_TP_V6__": str(bar_width(of_tp_v6, max_tp)),
        "__ST_PASS__": str(st["passed"]),
        "__ST_TOTAL__": str(st["total"]),
        "__OF_PASS__": str(of["passed"]),
        "__OF_TOTAL__": str(of["total"]),
        "__TEST_ROWS__": test_rows,
        "__VIDEO_CALL_BLOCK__": video_call_block,
    }

    output = template
    for key, val in replacements.items():
        output = output.replace(key, val)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build a C3 HTML report from real ACL test evidence (.log or .json) or run tests live."
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run build_network.py for both static and openflow modes first, save evidence, then build index.html.",
    )
    parser.add_argument(
        "--backup",
        default="bond",
        choices=("bond", "static"),
        help="Backup mode passed to build_network.py when using --run (default: bond).",
    )
    parser.add_argument(
        "--static",
        type=Path,
        default=None,
        help="Path to Static ACL evidence file (.log or .json).",
    )
    parser.add_argument(
        "--openflow",
        type=Path,
        default=None,
        help="Path to OpenFlow ACL evidence file (.log or .json).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=SITE_PAGE,
        help="Output HTML page (default: docs/c3/index.html).",
    )
    args = parser.parse_args()

    if args.out.suffix.lower() != ".html":
        parser.error("--out must name an HTML file")
    if args.run:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        # A failed run leaves its diagnostic logs here without replacing good data.
        pending = Path(tempfile.mkdtemp(prefix=".pending-", dir=EVIDENCE_DIR))
        summary = benchmark_rounds(pending, args.backup)
        st_data, of_data = summary["static"], summary["openflow"]
        st_path = of_path = EVIDENCE_DIR / "acl_evidence.json"
    else:
        st_path = args.static or find_default_file("static")
        of_path = args.openflow or find_default_file("openflow")

        if not st_path or not of_path:
            print(
                "[ERROR] No evidence files found.\n"
                "Run everything automatically:\n"
                "  python3 C3/make_page.py --run\n\n"
                "Or pass existing evidence files:\n"
                "  python3 C3/make_page.py --static C3/evidence/static.log --openflow C3/evidence/openflow.log",
                file=sys.stderr,
            )
            sys.exit(2)

        st_data = load_evidence_file(st_path, "static")
        of_data = load_evidence_file(of_path, "openflow")

    if (st_data["mode"] != "static" or of_data["mode"] != "openflow"
            or st_data["backup_mode"] != of_data["backup_mode"]):
        raise ValueError("Evidence must compare static and OpenFlow using the same backup mode")
    html_output = generate_html(
        st=st_data,
        of=of_data,
        st_source=st_path.name,
        of_source=of_path.name,
    )
    if args.run:
        publish_evidence(pending, summary)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html_output, encoding="utf-8")
    print(f"[OK] Generated report page at {args.out}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(2)
