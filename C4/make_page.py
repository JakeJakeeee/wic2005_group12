"""Build docs/c4/index.html from saved lab sessions. Run from the repository root."""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, "docs")
from make_site import CSS, esc, load_site, nav

EVIDENCE = Path("C4/evidence")
OUT = Path("docs/c4/index.html")

# Keep the group site's navigation, cards and tables. Wide evidence tables scroll on phones.
STYLE = """
.steps{grid-template-columns:repeat(4,1fr)}
.steps .card{border-top:3px solid #14766c}
.steps .name{color:#115e56}
.flow{display:flex;align-items:center;gap:.6rem;margin:1rem 0}
.flow div{flex:1;text-align:center;background:#eff8f6;padding:.8rem;border-radius:8px}
.flow strong{display:block;color:#115e56}
.flow span{color:#14766c;font-size:1.5rem}
.flow span::before{content:"↔"}
.jump{display:flex;flex-wrap:wrap;gap:.5rem 1.25rem}
.scroll{overflow-x:auto}
.scroll table{width:100%}
td{vertical-align:top}
summary{color:#155a95}
td pre{max-width:min(50vw,580px);max-height:18rem}
.traffic td{white-space:nowrap;font-variant-numeric:tabular-nums}
.note{padding:.75rem 1rem;border-left:4px solid #14766c;background:#eff8f6}
.measurements{border-left:3px solid #d0d7de;padding-left:1rem;margin:1rem 0}
.measurements h4,.measurements p{margin:.4rem 0}
section{margin:2rem 0}
.bad{font-weight:600}
@media(max-width:800px){
  .steps{grid-template-columns:repeat(2,1fr)}
  .flow{flex-direction:column;align-items:stretch;gap:.2rem}
  .flow span{text-align:center;line-height:1}
  .flow span::before{content:"↕"}
}
@media(max-width:460px){.steps{grid-template-columns:1fr}}
"""


def workflow():
    steps = [
        ("CHECK", "Check both configuration files against their YANG rules. Stop if either file is invalid."),
        ("PLAN", "Read the running network with gNMI Get. Show what would change."),
        ("APPLY", "Ask for approval and send the changes in one gNMI Set. Skip this write if nothing changed."),
        ("VERIFY", "Read the settings again. Test IPv4, IPv6 and whether tenants can reach only the allowed services."),
    ]
    cards = "".join(
        f'<div class="card"><div class="id">Step {i}</div><div class="name">{name}</div>{text}</div>'
        for i, (name, text) in enumerate(steps, 1)
    )
    return f'<div class="cards steps">{cards}</div>'


def has_error(output):
    # A confirmation prompt can share its line with the next message.
    return re.search(r"\[(?:ERROR|FAIL|INCOMPLETE|REJECTED|BLOCKED)\]|Unknown command", output)


def command_result(command, output):
    """Use only the result printed for this command, never a pass from a later command."""
    if "Unknown command" in output:
        return "Command not recognised"
    if has_error(output):
        return '<span class="bad">Check log</span>'
    if command == "test-curveball":
        if "[PASS] Curveball traffic checks completed." in output:
            return "Traffic test completed"
        return "Incomplete traffic test"
    if "[PASS] Rollback confirmed by a fresh Get" in output:
        return "Rollback verified by Get"
    removed = re.search(r"\[TEST FAULT\] Removed (\S+)", output)
    if removed:
        return "Removed " + esc(removed[1])
    if "[DRIFT]" in output:
        return "Drift detected"
    if "[PASS] No drift" in output:
        return "No drift"
    if "[PASS] VERIFY - configuration, dual-stack services and tenant isolation" in output:
        return '<span class="res">Verified</span>'
    if command == "plan" and "PLAN - " in output:
        return "Preview only"
    if command == "check" and "[PASS] C2/topology.yaml is valid" in output:
        return "Validated"
    return "Result unconfirmed"


def command_row(command, output):
    plan = re.search(r"^PLAN - (\d+) changed setting", output, re.M)
    changes = plan[1] if plan else "—"
    writes = "—"
    if "APPLY - one gNMI Set" in output:
        writes = "1"
    elif "APPLY - zero Set requests" in output:
        writes = "0"

    # The parent queue rate in the Linux plan is in kbit/s, not measured throughput.
    rates = set(re.findall(r"^    1:1 \{'rate': (\d+).*? -> \{'rate': (\d+)", output, re.M))
    label = esc(command)
    if len(rates) == 1:
        old, new = rates.pop()
        label += f" · {int(old)/1000:g} → {int(new)/1000:g} Mbps"
    elif "/bond mode active-backup -> balance-tlb" in output:
        label += " · active-backup → balance-tlb"
    return f"""<tr><td><details><summary>{label}</summary><pre>{esc(output.strip())}</pre></details></td>
<td>{changes}</td><td>{writes}</td><td>{command_result(command, output)}</td></tr>"""


def failure_counts(lines, result):
    """Count packets sent while the link was down and match them by sequence number."""
    missing = ("—", "—")
    cut = restored = arrivals = sent = None
    for line in lines:
        if line.endswith(" disconnected"):
            cut = line.split()[0]
            restored = arrivals = sent = None
        elif line.endswith(" restored"):
            restored = line.split()[0]
        elif line.startswith("UDP arrivals [seq, ms] "):
            arrivals = line.removeprefix("UDP arrivals [seq, ms] ")
        elif line.startswith("UDP send times [ms] "):
            sent = line.removeprefix("UDP send times [ms] ")

    totals = re.search(r"UDP lost (\d+)/(\d+)", result)
    if not all((cut, restored, arrivals, sent, totals)):
        return missing
    try:
        start = float(cut.removesuffix("s")) * 1000
        end = float(restored.removesuffix("s")) * 1000
        times = json.loads(sent)
        received = {seq for seq, _ in json.loads(arrivals)}
        if len(times) != int(totals[2]) or len(times) - len(received) != int(totals[1]):
            return missing
        during = {seq for seq, time in enumerate(times) if start <= time < end}
    except (TypeError, ValueError):
        return missing
    total = len(during)
    if not total:
        return missing
    delivered = len(during & received)
    lost = total - delivered
    return (f"{delivered}/{total} ({delivered / total:.2%})",
            f"{lost}/{total} ({lost / total:.2%})")


def traffic_run(output, folder, repo, run):
    """Read one test-curveball command, keeping its four scenarios together."""
    rows = []
    summary = {}
    for count, cut, label in [("0", "False", "Call only"), ("1", "False", "Call + 1 upload"),
                              ("8", "False", "Call + 8 uploads"), ("8", "True", "Call + 8 uploads, one link cut")]:
        # Match the summary immediately after its scenario heading in session.txt.
        match = re.search(rf"^Uploads {count}, cut call uplink {cut}\n([^\n]+)", output, re.M)
        line = match[1] if match else ""
        log = folder / f"uploads-{count}-cut-{cut}.txt"
        delivered = lost = "—"
        if line and log.is_file():
            # Repeated tests append to the same log. Keep each run's packet records separate.
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            anchor = ""
            begin = 0
            for i, raw in enumerate(lines):
                if raw.rstrip() == line:
                    anchor = f"#L{i + 1}"
                    if cut == "True":
                        delivered, lost = failure_counts(lines[begin:i], line)
                    break
                if raw.startswith("Receiver "):
                    begin = i + 1
            label = f'<a href="{repo}/blob/main/{esc(log.as_posix())}{anchor}">{label}</a>'

        def value(pattern):
            found = re.search(pattern, line)
            return esc(found[1]) if found else "—"

        speed = value(r"Receiver ([\d.]+) Mbps")
        first = value(r"hv1-sw1 TX \+\d+ bytes \(([\d.]+%)\)")
        second = value(r"hv1-sw2 TX \+\d+ bytes \(([\d.]+%)\)")
        loss = value(r"UDP lost (\d+/\d+ \([\d.]+%\))")
        jitter = value(r"mean jitter ([\d.]+) ms")
        gap = value(r"max arrival gap ([\d.]+) ms")
        at_cut = value(r"gap across cut ([\d.]+) ms")
        if count == "8" and cut == "False":
            summary["Upload speed with both links (Mbps)"] = speed
            summary["Outgoing traffic on each link (sw1 / sw2)"] = f"{first} / {second}"
            summary["Call packets lost with both links"] = loss
        if cut == "True":
            summary["Total packet loss throughout the test"] = loss
            summary["Gap when the link failed (ms)"] = at_cut
            summary["Longest gap anywhere in the failure test (ms)"] = gap
            summary["Packets received during link failure"] = delivered
            summary["Packets lost during link failure"] = lost
        rows.append(f"""<tr><td>{label}</td><td>{speed}</td><td>{first} / {second}</td>
<td>{loss}</td><td>{jitter}</td><td>{gap}</td><td>{at_cut}</td></tr>""")

    complete = command_result("test-curveball", output) == "Traffic test completed"
    if not complete:
        summary = {}
    detail = f"""<details><summary>Run {run} · All four scenarios and raw logs</summary>
<div class="scroll"><table class="traffic"><thead><tr>
<th>Scenario</th><th>Total upload speed (Mbps)</th><th>Outgoing traffic<br>sw1 / sw2</th>
<th>Call packets lost / sent</th><th>Average jitter (ms)</th>
<th>Longest gap (ms)</th><th>Gap at link failure (ms)</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table></div></details>"""
    return summary, detail


def traffic_comparison(runs):
    """Show repeated runs side by side, with the full measurements below."""
    if not runs:
        return ""
    headers, details = [], []
    for i, (timing, summary, detail) in enumerate(runs, 1):
        stage = timing if summary else "Incomplete · check log"
        headers.append(f"<th scope='col'>Run {i}<br>{stage}</th>")
        details.append(detail)
    metrics = next((summary for _, summary, _ in runs if summary), {})
    rows = []
    for name in metrics:
        cells = "".join(f"<td>{summary.get(name, '—')}</td>" for _, summary, _ in runs)
        rows.append(f"<tr><th scope='row'>{name}</th>{cells}</tr>")
    comparison = '<p class="bad">No completed traffic test in this session.</p>'
    if rows:
        comparison = f"""<div class="scroll"><table><thead><tr>
<th scope="col">Eight simultaneous uploads with a call</th>{''.join(headers)}
</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"""
    repeat = ""
    if len(runs) > 1 and all(timing == "After repair" for timing, _, _ in runs):
        repeat = f"""<p>We ran <code>test-curveball</code> {len(runs)} times after repairing the fault.
Each column shows a repeat of the same test on the repaired network.</p>"""
    return f"""<div class="measurements"><h4>Did both links carry uploads? Did call packets still arrive?</h4>
{repeat}{comparison}{''.join(details)}</div>"""


def session_section(path, repo):
    text = path.read_text(encoding="utf-8", errors="replace")
    # Empty lines typed at the prompt can produce several C4> prefixes.
    parts = re.split(r"^(?:C4> )+Command (.+)$", text, flags=re.M)
    startup = parts[0]
    commands = list(zip(parts[1::2], parts[2::2]))
    labels = []
    if "Starting historical active-backup demo" in startup:
        labels.append("Deploying the Curveball Solution Through C4")
    if "Command fault remove-call-acl" in text:
        labels.append("Detecting and Restoring a Missing Video-Call Access Rule")
    if "Command fault remove-call-priority" in text:
        labels.append("Detecting and Restoring Missing Video-Call Priority")
    if "Command policy " in text and "/queues (rates in kbit/s)" in text:
        labels.append("Testing Access Policy and Bandwidth Changes")
    elif "Command policy " in text:
        labels.append("Testing access policies")
    elif "/queues (rates in kbit/s)" in text:
        labels.append("Testing Bandwidth")
    title = " · ".join(labels) or "Network session"
    warnings = ""
    if "[INCOMPLETE]" in text or not commands or commands[-1][0] != "exit":
        warnings = '<p class="bad">Session incomplete. Check the original log.</p>'
    notes = []
    if "Starting historical active-backup demo" in startup:
        notes.append("We started with the old network, where only one uplink could send uploads at a time.")
    elif "Starting current network" in startup and '"mode": "balance-tlb"' in startup:
        notes.append("This test started on the improved network with load balancing already enabled.")
    if "Command fault remove-call-acl" in text:
        notes.append("We removed the rule that allows start-up calls on UDP port 5004 to test whether C4 could detect and repair it.")
    if "Command fault remove-call-priority" in text:
        notes.append("We switched off call priority on one uplink to test whether C4 could detect and repair it.")
    if "Command test-rollback" in text:
        notes.append("We forced the first repair to fail. After rollback, the fault should still appear "
                     "until we run <code>apply</code> again.")
    if "Command policy " in text:
        notes.append("We tested adding, changing and removing a start-up access rule.")
    if "/queues (rates in kbit/s)" in text:
        notes.append("The Mbps values in the plan show how we changed the speed limit on each uplink. "
                     "Actual upload speeds can be lower.")

    rows, traffic = [], []
    timing = "During this session"
    for i, (command, output) in enumerate(commands):
        if (command == "apply" and "/bond mode active-backup -> balance-tlb" in output
                and "APPLY - one gNMI Set" in output and "[PASS] VERIFY -" in output
                and not has_error(output)):
            notes.append("C4 enabled load balancing through gNMI and verified the new settings, "
                         "IPv4 and IPv6 services, and tenant isolation.")
            timing = "After the upgrade"
        if "[TEST FAULT] Removed " in output:
            timing = "After removing a rule"
        if command == "drift" and "[PASS] No drift" in output and timing == "After removing a rule":
            timing = "After repair"
        if command == "test-curveball":
            if timing == "During this session" and any(cmd.startswith("fault ") for cmd, _ in commands[i+1:]):
                timing = "Before removing the rule"
            summary, detail = traffic_run(output, path.parent, repo, len(traffic) + 1)
            traffic.append((timing, summary, detail))
        if command != "exit":
            rows.append(command_row(command, output))

    intro = f'<p class="note">{" ".join(notes)}</p>' if notes else ""
    table = ""
    if rows:
        table = f"""<div class="scroll"><table><thead><tr><th>Command</th>
<th>Settings to change</th><th>gNMI Set requests</th><th>Recorded result</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>"""
    return title, f"""<section id="run-{esc(path.parent.name)}"><h3>{title}</h3>
<p class="meta">{esc(path.parent.name)} · <a href="{repo}/blob/main/{esc(path.as_posix())}">Full session.txt</a></p>
{warnings}{intro}{table}{traffic_comparison(traffic)}</section>"""


def build_page():
    site = load_site()
    part = next(p for p in site["parts"] if p["id"] == "c4")
    repo = esc(site["repository"].rstrip("/"))
    sessions = sorted(EVIDENCE.glob("*/session.txt"))
    links, reports = [], []
    for path in sessions:
        title, report = session_section(path, repo)
        links.append(f'<a href="#run-{esc(path.parent.name)}">{title}</a>')
        reports.append(report)
    if not reports:
        reports.append('<p class="bad">No recorded C4 sessions found. Results are unverified.</p>')
    decisions = "".join(
        f'<li><a href="{repo}/blob/main/{esc(path.as_posix())}">{esc(path.stem)}</a></li>'
        for path in sorted(Path("docs/adr").glob("C4-*.md"))
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>C4 · {esc(part['name'])} · {esc(site['title'])}</title><style>{CSS}{STYLE}</style></head>
<body>{nav('c4')}<main>
<h1>C4 · {esc(part['name'])}</h1>
<p class="meta">Owner {esc(part['owner'])} · <a href="{repo}/tree/main/C4">C4 source</a> ·
<a href="#evidence">{len(sessions)} saved sessions</a> · <a href="#run">Run the demos</a></p>
<p>C4 automates network changes. Type <code>apply</code> once to start the four steps below.
You review the plan and approve any changes before C4 updates the network.</p>
{workflow()}
<h2>How C4 reaches the running network</h2>
<p>The pipeline reads the desired settings from <code>C1/teras.yaml</code> and
<code>C2/topology.yaml</code>. Requests travel toward Mininet and results come back the same way.</p>
<div class="flow" role="group" aria-label="C4 requests and replies">
<div><strong>pipeline.py</strong>Compares settings and requests changes</div>
<span aria-hidden="true"></span>
<div><strong>gnmi_server.py</strong>Handles Get and Set requests</div>
<span aria-hidden="true"></span>
<div><strong>network.py</strong>Reads and updates live settings</div>
<span aria-hidden="true"></span>
<div><strong>Mininet</strong>Linux uplinks and OpenFlow rules</div>
</div>
<h2>What can I change with C4?</h2>
<ul>
<li><strong>Access policies.</strong> Add, modify or remove an extra TCP or UDP rule within one tenant.
For example, <code>policy add startup tcp 8080</code> proposes a new rule. After approval,
C4 saves it in C1 and uses C3’s OpenFlow rules to allow that traffic.</li>
<li><strong>Bandwidth.</strong> Change <code>uplink-mbps</code> in <code>C2/topology.yaml</code>
and run <code>apply</code>. C4 can raise the limit from 100 to 200 Mbps per uplink or restore it to 100 Mbps.</li>
<li><strong>Load balancing and call priority.</strong> Deploy the curveball fix with <code>apply</code>.
The improved network shares simultaneous uploads across two uplinks using <code>balance-tlb</code>
and gives start-up calls on UDP port 5004 priority.</li>
</ul>
<p>If a change fails during a gNMI Set, C4 tries to restore and verify the settings it saved before the change.
This is called <strong>rollback</strong>.</p>

<h2 id="evidence">Recorded evidence</h2>
<div class="jump">{''.join(links)}</div>
<p>Each session shows which network we started with and what C4 did.</p>
<p>The purpose of the curveball traffic tests is to verify
that the network continues to function correctly after C4
applies configuration changes. We measure upload speed,
uplink traffic distribution, packet loss, jitter and packet
arrival gaps to evaluate whether the improved network supports
simultaneous uploads and video calls, including during a
link failure.</p>
<p>First we simulated a call from <code>st1</code> to <code>st2</code> with no uploads, then with
one and eight uploads. In a separate test with eight uploads, we disconnected the link carrying
the call at 10 seconds and restored it at 20 seconds. Packet loss counts
missing packets, and jitter measures how much the delay varies between packets. Upload speed
combines all uploads. A 50% / 50% split means each uplink carried half the outgoing data.
A dash means a value was unavailable or did not apply. These tests cannot guarantee
uninterrupted real video calls.</p>

{''.join(reports)}
<h2 id="run">Run the demos</h2>
<p>Start each demo from the repository root in the course container. At <code>C4&gt;</code>,
enter one command at a time. When prompted, review the plan and type <code>apply</code> to approve it.
Finish with <code>exit</code> before starting another demo.</p>
<h3>1. Upgrade the old network</h3>
<pre>python3 -B -m C4.tests.lab --baseline C4/teras-c4-baseline.zip</pre>
<p>With the supplied files, expect the first <code>apply</code> to update three bonds and give calls
priority on six uplinks. The second should send zero Set requests. Then test uploads and a link failure.</p>
<pre>plan
apply
apply
test-curveball
exit</pre>
<h3>2. Test the improved network</h3>
<pre>python3 -B -m C4.tests.lab</pre>
<p>The network starts with the fix already in place. Expect zero changes at first.
Remove call priority on one uplink, then check that C4 detects it.
When <code>test-rollback</code> asks for confirmation, type <code>test</code> to force the repair to fail.</p>
<pre>plan
apply
fault remove-call-priority
drift
test-rollback
drift
apply
drift
apply
test-curveball
exit</pre>
<p>After rollback, <code>drift</code> should still show one missing setting.
After the approved repair, it should show no differences.</p>
<p>Rebuild this page from saved logs with <code>python3 -B C4/make_page.py</code>.
See the <a href="{repo}/blob/main/C4/README.md">C4 README</a> for setup and test instructions.</p>
<h2>Decision records</h2>
<ul>{decisions or '<li>No C4 decision record found.</li>'}</ul>
</main></body></html>
"""


def main():
    page = build_page()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page, encoding="utf-8", newline="\n")
    print(f"[WROTE] {OUT}")


if __name__ == "__main__":
    main()
