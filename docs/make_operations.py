"""Build the C5 and C6 reports from saved evidence. Run with python3 -m docs.make_operations."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path

from docs.make_site import CSS, esc, home_page, load_site, nav


def table(headers, rows):
    head = "".join(f"<th>{esc(cell)}</th>" for cell in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div style="overflow-x:auto"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def write_page(part, title, body, adr, style=''):
    base = load_site()["repository"] + "/blob/main"
    results = Path(f"{part.upper()}/evidence/offline.txt").read_text()
    heading = f'<p class="meta">TERAS HUB / {part.upper()} · GROUP 12</p>'
    if part in ("c5", "c6"):
        heading = ""
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · Teras Hub</title><style>{CSS}{style}</style></head>
<body>{nav(part)}{heading}
<h1>{esc(title)}</h1>{body}
<h2>Offline verification</h2>
<p>These test results are separate from the recorded Mininet session.</p>
<details><summary>View test output</summary><pre>{esc(results)}</pre></details>
<p><a href="{base}/{part.upper()}/README.md">Lab procedure</a> ·
<a href="{base}/docs/adr/{adr}.md">Decision record</a></p></body></html>
"""
    path = Path("docs") / part / "index.html"
    path.parent.mkdir(exist_ok=True)
    path.write_text(document)
    print(f"[WROTE] {path}")


def gallery(part):
    """Only publish files explicitly placed in the component's screenshot folder."""
    formats = {".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".png": "png"}
    items = []
    for path in sorted(Path(part, "evidence/screenshots").glob("*")):
        kind = formats.get(path.suffix.lower())
        if not kind or path.is_symlink() or not path.is_file():
            continue
        label = esc(path.stem.replace("_", " ").replace("-", " "))
        encoded = b64encode(path.read_bytes()).decode("ascii")
        if part == "C5":
            # Several submitted filenames describe the same action. Identify the
            # manual ACL test separately from the automatic priority test.
            captions = {
                "Promotheus fault remove-call-priority ": "Call priority removed",
                "Promotheus fault remove-call-priority after": "After automatic priority repair",
                "Promotheus fault remove-call-priority before ": "Before the ACL test",
                "Promotheus fault remove-call-priority (manual) ": "Grafana · ACL change awaiting manual review",
                "Promotheus fault remove-call-priority after ": "After the approved ACL restoration",
            }
            order = {stem: i for i, stem in enumerate(captions)}
            sort_key = ("Promotheus", order[path.stem]) if path.stem in order else (path.name, 0)
            label = esc(captions.get(path.stem, path.stem.replace("_", " ")))
            items.append((sort_key, f'<details class="shots"><summary>{label}</summary>'
                                    f'<img style="width:100%" loading="lazy" alt="{label}" '
                                    f'src="data:image/{kind};base64,{encoded}"></details>'))
            continue
        items.append(f'<figure style="margin:1rem 0"><figcaption>{label}</figcaption>'
                     f'<img style="width:100%;border-radius:8px" loading="lazy" alt="{label}" '
                     f'src="data:image/{kind};base64,{encoded}"></figure>')
    if part == "C5":
        items = [html for _, html in sorted(items, key=lambda x: x[0])]
    return "<h2>Lab screenshots</h2>" + "".join(items) if items else ""


def security_runs():
    outputs = []
    for path in sorted(Path("C4/evidence").glob("*/session.txt"), reverse=True):
        for block in path.read_text().split("Command test-security\n")[1:]:
            checks = [line for line in block.split("C4>")[0].splitlines()
                      if line.startswith(("[PASS] VERIFY", "[PASS] C4 rejected", "[C6]",
                                          "[PASS] Authenticated", "[ERROR]"))]
            if checks:
                outputs.append(f"<p>{esc(path)}</p><pre>{esc(chr(10).join(checks))}</pre>")
    return "<h2>Recorded management checks</h2>" + "".join(outputs) if outputs else ""


def build_c5():
    from C5 import report

    generated = datetime.now(report.MYT).strftime("%Y-%m-%d %H:%M MYT")
    write_page("c5", "C5 · Uplink monitoring and automatic repair", f"""
<p class="meta">Owner Titustyf · generated {generated} ·
<a href="{esc(load_site()['repository'])}/tree/main/C5">C5 folder</a></p>
<p>Prometheus tracks all six Mininet uplinks. Grafana displays traffic and alerts.
C5 can restore missing call priority through the C4 management API.</p>
{report.measurements(Path("C5/evidence"))}
<h2>Automatic repair history</h2>
<p>Three matching checks must find one missing set of call filters. C4 applies one gNMI Set and verifies
traffic and isolation. Other changes require review. A 60-second cooldown and a limit of three attempts
per ten minutes prevent repeated writes. A failed repair stops automation for the session.</p>
{report.monitor_report(Path("C4/evidence"), table)}
{gallery("C5")}
<details><summary>Reproduce the demonstration</summary><pre>sudo bash C5/start.sh</pre>
<p>Open Grafana on localhost port 3000. At the C4 prompt, remove one uplink's priority rules and wait for the repair.</p>
<pre>fault remove-call-priority
monitor-status
drift
test-curveball</pre>
<p>While the lab runs, save measurements in a second host terminal. Rebuild the report after collecting evidence.</p>
<pre>python3 C5/verify_stack.py --require-repair
python3 C5/make_page.py</pre></details>
""", "C5-01-monitoring", report.STYLE)


def build_c6():
    logs = sorted(Path("C6/evidence").glob("docker-*.txt"))
    container = ""
    if logs:
        latest = logs[-1]
        container = (f"<h2>Container security tests</h2><p>{esc(latest.name)}</p>"
                     f"<pre>{esc(latest.read_text())}</pre>")
    model = Path("C6/threat-model.md").read_text()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in model.splitlines() if line.startswith("|")]
    generated = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M MYT")
    write_page("c6", "C6 · Tenant and management security", f"""
<p class="meta">Owner Titustyf · generated {generated} ·
<a href="{esc(load_site()['repository'])}/tree/main/C6">C6 folder</a></p>
<p>{esc(model.splitlines()[2])}</p>
{security_runs()}
{container}
{gallery("C6")}
<h2>Threat model</h2>{table(rows[0], rows[2:])}
<h2>Demonstrate protection</h2>
<p>From the Ubuntu host, run the security suite and open the lab.</p>
<pre>sudo bash C6/start.sh</pre>
<p>At the C4 prompt, run these commands on a healthy deployment.</p>
<pre>verify
test-security
drift</pre>
<p>The test swaps two roles in memory. C4 must reject the candidate before deployment.
The authenticated client must still read the same configuration before and after a certificate-free request fails.
The separate offline TLS test checks the exact failure reason.</p>
""", "C6-01-security")


if __name__ == "__main__":
    Path("docs/index.html").write_text(home_page())
    build_c5()
    build_c6()
