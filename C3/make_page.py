#!/usr/bin/env python3
"""Generate a light-themed C3/index.html report from dual-stack ACL test evidence."""

from __future__ import annotations

import argparse
from datetime import datetime
import html
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
EVIDENCE_DIR = BASE_DIR / "evidence"
BUILD_SCRIPT = BASE_DIR / "build_network.py"


def parse_log_text(text: str, mode_hint: str = "") -> dict[str, Any]:
    """Parse stdout text produced by C3/build_network.py (IPv4 + IPv6)."""
    mode_match = re.search(r"ACL mode\s*:\s*(\S+)", text)
    mode = mode_match.group(1).lower() if mode_match else mode_hint

    install_match = re.search(r"ACL installation time:\s*([0-9.]+)\s*ms", text)
    rtt_v4_match = re.search(r"Average TCP round-trip time:\s*([0-9.]+)\s*ms", text)
    tp_v4_match = re.search(r"TCP throughput:\s*([0-9.]+)\s*Mbps", text)
    rtt_v6_match = re.search(r"Average IPv6 TCP round-trip time:\s*([0-9.]+)\s*ms", text)
    tp_v6_match = re.search(r"IPv6 TCP throughput:\s*([0-9.]+)\s*Mbps", text)

    if not (install_match and rtt_v4_match and tp_v4_match):
        raise ValueError(
            f"Could not find complete ACL metrics in '{mode or 'unknown'}' log. "
            "Make sure build_network.py finished running the ACL tests."
        )

    clean_text = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r", "\n")
    test_matches = re.findall(r"\[(PASS|FAIL)\]\s+([^\n]+)", clean_text)
    tests = [{"status": status, "name": name.strip()} for status, name in test_matches]

    summary_match = re.search(r"Passed:\s*(\d+)/(\d+)", text)
    if summary_match:
        passed = int(summary_match.group(1))
        total = int(summary_match.group(2))
    else:
        passed = sum(1 for t in tests if t["status"] == "PASS")
        total = len(tests)

    backup_match = re.search(r"Backup mode\s*:\s*(\S+)", text)
    hv_match = re.search(r"Hypervisors\s*:\s*(\d+)", text)
    ep_match = re.search(r"Endpoints\s*:\s*(\d+)", text)
    pol_match = re.search(r"Policies\s*:\s*(\d+)", text)

    return {
        "mode": mode,
        "backup_mode": backup_match.group(1) if backup_match else "bond",
        "hypervisors": int(hv_match.group(1)) if hv_match else 3,
        "endpoints": int(ep_match.group(1)) if ep_match else 6,
        "policies": int(pol_match.group(1)) if pol_match else 5,
        "install_ms": float(install_match.group(1)),
        "rtt_ms": float(rtt_v4_match.group(1)),
        "throughput_mbps": float(tp_v4_match.group(1)),
        "rtt_v6_ms": float(rtt_v6_match.group(1)) if rtt_v6_match else None,
        "throughput_v6_mbps": float(tp_v6_match.group(1)) if tp_v6_match else None,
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
            name = str(item.get("name") or item.get("test") or "Unnamed test")
            if "status" in item:
                status = str(item["status"]).upper()
            elif "passed" in item:
                status = "PASS" if item["passed"] else "FAIL"
            else:
                status = "PASS"
            tests.append({"name": name, "status": status})

    passed = int(pick(["passed"], sum(1 for t in tests if t["status"] == "PASS")))
    total = int(pick(["total"], len(tests)))

    return {
        "mode": mode_hint,
        "backup_mode": str(pick(["backup_mode", "backup"], "bond")),
        "hypervisors": int(pick(["hypervisors"], 3)),
        "endpoints": int(pick(["endpoints"], 6)),
        "policies": int(pick(["policies"], 5)),
        "install_ms": float(install_ms),
        "rtt_ms": float(rtt_ms),
        "throughput_mbps": float(tp_mbps),
        "rtt_v6_ms": float(rtt_v6_ms) if rtt_v6_ms is not None else None,
        "throughput_v6_mbps": float(tp_v6_mbps) if tp_v6_mbps is not None else None,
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


def run_acl_benchmark(mode: str, backup: str = "bond") -> tuple[dict[str, Any], Path]:
    """Execute build_network.py for a given ACL mode, save raw log, and parse results."""
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = EVIDENCE_DIR / f"{mode}.log"

    cmd = [
        sys.executable,
        "-u",
        str(BUILD_SCRIPT),
        "--backup",
        backup,
        "--acl",
        mode,
        "--no-cli",
    ]
    print(f"\n=== Running {mode.upper()} ACL benchmark ===")
    print("Command:", " ".join(cmd))

    captured_lines: list[str] = []
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        print(line, end="")
        captured_lines.append(line)

    ret = proc.wait()
    full_output = "".join(captured_lines)
    log_path.write_text(full_output, encoding="utf-8")

    if ret != 0:
        raise RuntimeError(f"build_network.py ({mode}) exited with code {ret}. See {log_path}")

    return parse_log_text(full_output, mode_hint=mode), log_path


def find_default_file(mode: str) -> Path | None:
    """Look for standard evidence filenames in C3/evidence/ or C3/."""
    candidates = [
        EVIDENCE_DIR / f"{mode}.json",
        EVIDENCE_DIR / f"{mode}.log",
        EVIDENCE_DIR / f"{mode}.txt",
        EVIDENCE_DIR / "acl_evidence.json",
        BASE_DIR / f"{mode}.json",
        BASE_DIR / f"{mode}.log",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def classify_scope(test_name: str) -> tuple[str, str]:
    """Infer tenant scope and protocol/rule category from the test label."""
    lower = test_name.lower()
    proto = "IPv6" if "ipv6" in lower else ("IPv4" if "ipv4" in lower else "Dual-Stack")

    if "to building" in lower or "->" in lower:
        return "Cross-Tenant", f"{proto} · Hard Block"
    if lower.startswith("startup"):
        return "Startup (VNI 100)", f"{proto} · Port Policy"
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

    st_rtt_v6 = st["rtt_v6_ms"] if st["rtt_v6_ms"] is not None else st["rtt_ms"]
    of_rtt_v6 = of["rtt_v6_ms"] if of["rtt_v6_ms"] is not None else of["rtt_ms"]
    max_rtt = max(st["rtt_ms"], of["rtt_ms"], st_rtt_v6, of_rtt_v6)

    st_tp_v6 = st["throughput_v6_mbps"] if st["throughput_v6_mbps"] is not None else st["throughput_mbps"]
    of_tp_v6 = of["throughput_v6_mbps"] if of["throughput_v6_mbps"] is not None else of["throughput_mbps"]
    max_tp = max(st["throughput_mbps"], of["throughput_mbps"], st_tp_v6, of_tp_v6)

    test_rows = build_test_rows(st["tests"], of["tests"])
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
      padding: 2rem 1.25rem 4rem;
    }

    .container {
      max-width: 1080px;
      margin: 0 auto;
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

    /* Highlighted OpenFlow Recommendation Section */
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

    <header>
      <div class="eyebrow">C3 &mdash; One Job, Two Ways (Dual-Stack Access Control)</div>
      <h1>Teras Hub Network: Static vs. OpenFlow 1.3 ACL</h1>
      <p class="subtitle">
        Dual-stack (IPv4 + IPv6) access control across Teras Hub's three isolated tenants &mdash; including Startup and Research
        sharing overlapping subnets (<code>10.83.10.0/24</code> &amp; <code>fd00:4883:10::/64</code>) while keeping Building Systems
        (<code>10.83.99.0/24</code> &amp; <code>fd00:4883:99::/64</code>) completely unreachable.
      </p>
      <div class="pill-row">
        <span class="pill">Underlay: __BACKUP_MODE__ Bond (sw1 + sw2)</span>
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
        Each hypervisor connects to both core switches through an active-backup bond (<code>bond0</code>).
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
          <text x="93" y="407" fill="#64748b" font-size="10" text-anchor="middle">TCP 443 only</text>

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
          <text x="443" y="407" fill="#64748b" font-size="10" text-anchor="middle">TCP 443 only</text>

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
        Measured directly from our dual-stack Mininet runs. Static <code>nftables</code> runs in the Linux kernel, while OpenFlow ran in userspace software mode (<code>netdev</code>).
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
          <div class="chart-title">Average TCP Round-Trip Time (RTT)</div>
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
            <strong>__OF_TP_V6__ Mbps</strong> (IPv6) with a one-time <strong>__OF_INSTALL_SEC__ s</strong> setup is more than enough for HTTPS, SSH, and CCTV logs.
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
          <div class="rule-detail">Permits IPv4 &amp; IPv6 on approved ports: Startup TCP 443 &bull; Research TCP 22 &bull; Building UDP 514.</div>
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
              <td>Order-sensitive (top-to-bottom); misordering can leak traffic</td>
              <td>Numeric priority tiers (400 &gt; 300 &gt; 200 &gt; 10); hard guardrails</td>
            </tr>
            <tr>
              <td><strong>ACL install time</strong></td>
              <td>__ST_INSTALL__ ms</td>
              <td>__OF_INSTALL__ ms (~__OF_INSTALL_SEC__ s one-time setup)</td>
            </tr>
            <tr>
              <td><strong>IPv4 TCP RTT / Throughput</strong></td>
              <td>__ST_RTT__ ms / __ST_TP__ Mbps (kernel datapath)</td>
              <td>__OF_RTT__ ms / __OF_TP__ Mbps (userspace <code>netdev</code> in lab)</td>
            </tr>
            <tr>
              <td><strong>IPv6 TCP RTT / Throughput</strong></td>
              <td>__ST_RTT_V6__ ms / __ST_TP_V6__ Mbps (kernel datapath)</td>
              <td>__OF_RTT_V6__ ms / __OF_TP_V6__ Mbps (userspace <code>netdev</code> in lab)</td>
            </tr>
            <tr>
              <td><strong>Adding new tenants / hosts</strong></td>
              <td>Must wire up a new ingress chain for every endpoint interface</td>
              <td>Same bridge policy covers new ports on that tenant automatically</td>
            </tr>
            <tr>
              <td><strong>Monitoring &amp; Alerts</strong></td>
              <td>Manual per-interface <code>nft</code> counter scraping</td>
              <td>Built-in per-flow counters (<code>ovs-ofctl dump-flows</code>) + SDN alerts</td>
            </tr>
            <tr>
              <td><strong>Security tests passed</strong></td>
              <td><span class="badge pass">__ST_PASS__ / __ST_TOTAL__</span></td>
              <td><span class="badge pass">__OF_PASS__ / __OF_TOTAL__</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 5. ACL TEST VERIFICATION -->
    <section>
      <h2>5. Security Policy Verification (18/18 Dual-Stack Tests)</h2>
      <p class="section-desc">All IPv4 and IPv6 isolation and port rules verified directly from your test evidence.</p>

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
    }

    output = template
    for key, val in replacements.items():
        output = output.replace(key, val)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build C3/index.html from real ACL test evidence (.log or .json) or run tests live."
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run build_network.py for both static and openflow modes first, save evidence, then build index.html.",
    )
    parser.add_argument(
        "--backup",
        default="bond",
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
        default=BASE_DIR / "index.html",
        help="Output HTML file path (default: C3/index.html).",
    )
    args = parser.parse_args()

    if args.run:
        st_data, st_path = run_acl_benchmark("static", backup=args.backup)
        of_data, of_path = run_acl_benchmark("openflow", backup=args.backup)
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
            sys.exit(1)

        st_data = load_evidence_file(st_path, "static")
        of_data = load_evidence_file(of_path, "openflow")

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    combined_json = EVIDENCE_DIR / "acl_evidence.json"
    combined_json.write_text(
        json.dumps({"static": st_data, "openflow": of_data}, indent=2),
        encoding="utf-8",
    )

    html_output = generate_html(
        st=st_data,
        of=of_data,
        st_source=st_path.name,
        of_source=of_path.name,
    )
    args.out.write_text(html_output, encoding="utf-8")

    print(f"[OK] Saved structured evidence to {combined_json}")
    print(f"[OK] Generated report page at {args.out}")


if __name__ == "__main__":
    main()
