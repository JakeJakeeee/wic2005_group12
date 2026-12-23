"""Build the C5 and C6 reports from saved evidence. Run with python3 -m docs.make_operations."""
import json
from pathlib import Path

from docs.make_site import CSS, esc, home_page, load_site, nav


def table(headers, rows):
    head = "".join(f"<th>{esc(cell)}</th>" for cell in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div style="overflow-x:auto"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def write_page(part, title, body, adr):
    base = load_site()["repository"] + "/blob/main"
    results = Path(f"{part.upper()}/evidence/offline.txt").read_text()
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · Teras Hub</title><style>{CSS}</style></head>
<body>{nav(part)}<p class="meta">TERAS HUB / {part.upper()} · GROUP 12</p>
<h1>{esc(title)}</h1>{body}
<h2>Offline verification</h2>
<p>These are local tests. Use the lab procedure to collect live results.</p>
<details><summary>View test output</summary><pre>{esc(results)}</pre></details>
<p><a href="{base}/{part.upper()}/README.md">Lab procedure</a> ·
<a href="{base}/docs/adr/{adr}.md">Decision record</a></p></body></html>
"""
    path = Path("docs") / part / "index.html"
    path.parent.mkdir(exist_ok=True)
    path.write_text(document)


def live_table():
    reports = sorted(Path("C5/evidence").glob("live-*.json"))
    if not reports:
        return "<p>No live Prometheus snapshot has been saved. Run the host check while the lab is active.</p>"
    report = json.loads(reports[-1].read_text())
    def values(key):
        return {r["metric"]["port"]: f'{float(r["value"][1])/1e6:.3f}' for r in report[key]}
    tx, rx, peak = map(values, ("tx_bps", "rx_bps", "peak_tx_bps"))
    return f"<p>{esc(reports[-1].name)} · Snapshot in Mbit/s</p>" + table(
        ["Uplink", "Transmit", "Receive", "Peak TX over 5 minutes"],
        [(p, tx[p], rx[p], peak[p]) for p in sorted(tx)])


if __name__ == "__main__":
    Path("docs/index.html").write_text(home_page())
    write_page("c5", "Uplink monitoring and automatic repair", f"""
<p>Prometheus reads the six Mininet uplinks every two seconds. Grafana shows transmit and receive
rates, packet drops, configuration drift and verified repairs.</p>
<div class="cards"><div class="card"><b>Observe</b><p>Three identical checks must find one missing set of call filters.</p></div>
<div class="card"><b>Repair</b><p>C4 reviews the difference, applies one gNMI Set and verifies traffic and isolation.</p></div>
<div class="card"><b>Stop safely</b><p>Wait 60 seconds between attempts. Stop after a failure or when a fourth attempt is requested in ten minutes.</p></div></div>
<h2>Local demonstration</h2><pre>sudo bash C5/start.sh</pre>
<p>Open Grafana on localhost port 3000. Use the temporary login printed by the launcher.
At the C4 prompt, remove one uplink's priority rules and wait for the repair.</p>
<pre>fault remove-call-priority
monitor-status
drift
test-curveball</pre>
<p>While the lab runs, save the live measurements from another host terminal.</p>
<pre>python3 C5/verify_stack.py --require-repair
python3 -m docs.make_operations</pre>
<h2>Uplink measurements</h2>{live_table()}
<p>Interface rates include tunnel traffic. Use the curveball receiver logs for application throughput and call gaps.</p>
""", "C5-01-monitoring")
    model = Path("C6/threat-model.md").read_text()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in model.splitlines() if line.startswith("|")]
    write_page("c6", "Tenant and management security", f"""
<p>{esc(model.splitlines()[2])}</p>
<h2>Threat model</h2>{table(rows[0], rows[2:])}
<h2>Demonstrate protection</h2>
<p>At the C4 prompt, run these commands on a healthy deployment.</p>
<pre>verify
test-security
drift</pre>
<p>The test swaps two roles in memory. C4 must reject the candidate before deployment.
The authenticated client must still read the same configuration before and after a certificate-free request fails.
The separate offline TLS test checks the exact failure reason.</p>
""", "C6-01-security")
