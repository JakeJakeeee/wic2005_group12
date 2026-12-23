import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, "docs")                       
from make_site import CSS, esc, load_site, nav               

EVIDENCE = Path("curveball/evidence")
BEFORE = EVIDENCE / "baseline" / "20261220-195057-324645Z"   # the official "before" run
AFTER = EVIDENCE / "improved" / "20261220-200137-118708Z"    # the official "after" run
PAGE = Path("docs/curveball/index.html")

# One pattern per number we want from a summary line
FIELDS = {
    "mbps": r"Receiver ([\d.]+) Mbps",                       # throughput the receiver saw
    "sw1": r"hv1-sw1 TX \+\d+ bytes \(([\d.]+)%\)",          # share of bytes on the sw1 uplink
    "sw2": r"hv1-sw2 TX \+\d+ bytes \(([\d.]+)%\)",          # share of bytes on the sw2 uplink
    "loss": r"UDP lost \d+/\d+ \(([\d.]+)%\)",               # call packets lost
    "jitter": r"mean jitter ([\d.]+) ms",                    # call jitter
    "gap": r"max arrival gap ([\d.]+) ms",                   # longest gap between call packets
    "before": r"sender Mbps before ([\d.]+)",                # cable test: speed before the cut
    "during": r"during ([\d.]+)",                            # cable test: speed while cut
    "after": r"after ([\d.]+)",                              # cable test: speed after the repair
    "cut_gap": r"gap across cut ([\d.]+) ms",                # cable test: call gap at the cut
}


def read_summary(folder):
    """Return {test name: [one dict of numbers per round]} from 07-summary.txt."""
    tests = {}
    for line in (folder / "07-summary.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"(\d\d-[\w-]+) round \d+ \| (.*)", line)  
        if not m:
            continue                                             
        values = {}
        for name, pattern in FIELDS.items():
            found = re.search(pattern, m.group(2))
            if found:
                values[name] = float(found.group(1))          
        tests.setdefault(m.group(1), []).append(values)
    return tests

# The before/after table: (label, test, number, unit, median or range)
ROWS = [
    ("One upload", "04-single-upload", "mbps", " Mbit/s", "median"),
    ("Eight uploads at once", "05-multiple-uploads", "mbps", " Mbit/s", "median"),
    ("Second uplink's share of bytes (eight uploads)", "05-multiple-uploads", "sw2", "%", "range"),
    ("Call jitter (eight uploads)", "05-multiple-uploads", "jitter", " ms", "range"),
    ("Call loss (eight uploads)", "05-multiple-uploads", "loss", "%", "range"),
    ("Call loss with no uploads (control)", "08-call-only", "loss", "%", "range"),
    ("Call's uplink cut: speed before the cut", "06-failover", "before", " Mbit/s", "median"),
    ("Call's uplink cut: speed while cut", "06-failover", "during", " Mbit/s", "median"),
    ("Call's uplink cut: speed after the repair", "06-failover", "after", " Mbit/s", "median"),
    ("Call's uplink cut: call gap at the cut", "06-failover", "cut_gap", " ms", "range"),
]


def describe(rounds, field, unit, how):
    """Turn the rounds of one test into text: a median, or a range from lowest to highest."""
    values = [r[field] for r in rounds if field in r]              # this number from every round
    if how == "median":
        return f"{statistics.median(values):.2f}{unit}"            # the middle round
    low, high = min(values), max(values)
    if low == high:
        return f"{low:.2f}{unit}"                                  # all rounds the same
    return f"{low:.2f} to {high:.2f}{unit}"                         # lowest to highest round


def compare(before, after):
    """One (label, before text, after text) row for every line of ROWS."""
    rows = []
    for label, test, field, unit, how in ROWS:
        rows.append((label, describe(before[test], field, unit, how), describe(after[test], field, unit, how)))
    return rows

TESTS = [                                               # the four experiments, in the order we show them
    ("08-call-only", "Call alone, no uploads (control)"),
    ("04-single-upload", "One upload and the call"),
    ("05-multiple-uploads", "Eight uploads at once and the call"),
    ("06-failover", "Eight uploads and the call, with the call's uplink cut at 10 s and repaired at 20 s"),
]


def gh(path, text=None):
    """A link to a file or folder in the GitHub repository."""
    kind = "tree" if Path(path).is_dir() else "blob"                 # folders and files use different URLs
    url = f"{load_site()['repository']}/{kind}/main/{path}"
    return f"<a href='{esc(url)}'><code>{esc(text or path)}</code></a>"


def table(head, rows):
    """A simple HTML table; cells may already contain HTML."""
    top = "".join(f"<th>{h}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><tr>{top}</tr>{body}</table>"


def show(r, field, unit=""):
    """One number from one round, or a dash if that test does not have it."""
    return f"{r[field]:.2f}{unit}" if field in r else "-"


def round_tables(before, after):
    """Every round of every test, folded away under a click."""
    out = ""
    for test, title in TESTS:
        rows = []
        for mode, data in (("Before", before), ("After", after)):
            for n, r in enumerate(data[test], 1):
                rows.append([mode, n, show(r, "mbps", " Mbit/s"), f"{show(r, 'sw1', '%')} / {show(r, 'sw2', '%')}",
                             show(r, "loss", "%"), show(r, "jitter", " ms"), show(r, "gap", " ms"),
                             show(r, "cut_gap", " ms")])
        head = ["Run", "Round", "Throughput", "sw1 / sw2 share", "Call loss", "Call jitter",
                "Longest call gap", "Gap at the cut"]
        out += f"<details><summary>{esc(title)} · <code>{test}</code></summary>{table(head, rows)}</details>"
    return out

EXTRA_CSS = """
blockquote{border-left:4px solid #d0d7de;margin:.6rem 0;padding:.2rem 1rem;color:#59636e}
"""


def top_sections(before, after):
    """Brief, our answer, how we tested, cause, options and the fix."""
    many_after = after["05-multiple-uploads"]
    cut_after = after["06-failover"]
    speed = statistics.median(r["mbps"] for r in many_after)            # eight uploads, after
    jitter = max(r["jitter"] for r in many_after)                        # worst call jitter, after
    cut_gap = max(r["cut_gap"] for r in cut_after)                       # worst call gap at the cut, after
    repaired = statistics.median(r["after"] for r in cut_after)          # speed after the repair, after
    idle = max(r["sw2"] for r in before["05-multiple-uploads"])          # sw2 share before the fix
    bonding = BEFORE / "02-bonding-qos.txt"
    return f"""
<h2>The exercise</h2>
<blockquote>
<p><b>Group 12 | Teras Hub exercise | Two uplinks, one busy</b></p>
<p>The start-up pays for two uplinks but sees one sitting idle during uploads. Staff upload several files while on video calls. They want faster uploads without call interruptions, even when a link fails.</p>
<p><b>One example you could try</b><br>In your lab, run one upload, then several simultaneous uploads with a steady stream representing a call. Record both uplink counters and gaps between arriving call packets. Repeat after disconnecting one uplink during the test.</p>
<p><b>Where to start</b><br>If total throughput improves but the call becomes choppy, has the change succeeded? What service promise can you defend with your measurements?</p>
<p>Use Step 3 of the mini-project brief. You can design a different test for the same problem.</p>
</blockquote>

<h2>Our answer</h2>
<div>
<p><b>No:</b> a faster upload that makes calls choppy is not a success, which is why the fix gives the start-up's calls priority as well as using both uplinks.</p>
<p><b>The service promise we can defend</b> (measured in our emulated lab with 100 Mbit/s uplinks):</p>
<ul>
<li>With both uplinks up, several uploads together get about <b>{speed:.0f} Mbit/s</b>, and call jitter stays at or below <b>{jitter:.2f} ms</b>.</li>
<li>If the uplink carrying the call fails, uploads continue at one-link speed and the call is interrupted for at most <b>{cut_gap:.0f} ms</b>.</li>
<li>After the repair, uploads return to about <b>{repaired:.0f} Mbit/s</b> on both uplinks.</li>
</ul>
<p>We do not promise zero call loss: about 1% of call packets are lost while uploads run, before and after the fix (see Limits).</p>
</div>

<p><b>Brief Step 3 on this page:</b> find the cause with evidence (section 1) · compare fixes in an ADR (section 2) · apply the fix through the pipeline (section 3) · verify nothing else broke (sections 4 and 5) · add an automatic check and show it catching the problem (section 6) · reflect (sections 8 and 9).</p>
<h2>How we tested</h2>
<p>{gh('curveball/experiment.py')} builds the network from the intent, then runs each test three times. A steady UDP stream on port 5004 (50 packets/s) stands in for the call; the uplink byte counters on <code>hv1</code> show which uplink carried the traffic.</p>
{table(["Test", "What runs", "What we record"], [
    ["Call only (control)", "The call alone, no uploads", "Call loss, jitter, longest gap"],
    ["One upload", "One TCP upload and the call", "Throughput, bytes per uplink, call quality"],
    ["Several uploads", "Eight TCP uploads at once and the call", "Throughput, bytes per uplink, call quality"],
    ["Uplink failure", "Eight uploads and the call; the uplink carrying the call is cut at 10 s and repaired at 20 s",
     "Speed before / during / after, call gap at the cut, uploads still progressing after the repair"],
])}
<p>Before the measurements, every run checks the intent and the tenant access rules: the start-up's UDP 5004 must pass and the research tenant's must be blocked ({gh(str(AFTER / '03-udp-access.txt'), '03-udp-access.txt')}).</p>

<h2>1. Cause: one uplink was idle</h2>
<ul>
<li>The bond was in <b>active-backup</b> mode, with only <code>hv1-sw1</code> active; the <code>hv1-sw2</code> uplink sent 0 bytes ({gh(str(bonding), '02-bonding-qos.txt')}).</li>
<li>With eight uploads, the second uplink carried {'<b>0%</b> of the bytes in every round' if idle == 0 else f'at most <b>{idle:.2f}%</b> of the bytes'}, and eight uploads were no faster than one. It only carried traffic while the first uplink was cut.</li>
<li>The first measurement, at the default 10 Gbit/s, showed the same idle uplink but could not show a gain, because no link filled up ({gh('curveball/evidence/before')}). Each uplink was therefore limited to 100 Mbit/s (<code>uplink-mbps: 100</code>), which gives the baseline above.</li>
</ul>

<h2>2. Options compared</h2>
<p>The options were compared in the decision record by how each one works with our wiring. Only the chosen option was measured against the baseline.</p>
{table(["Option", "Assessment", "Basis"], [
    ["LACP (802.3ad)", "Rejected: needs one switch, or a switch pair acting as one; each hypervisor connects to two independent switches", "Design: cannot form on this wiring"],
    ["balance-xor", "Rejected: both links send with one MAC address, which the two switches would learn on two ports", "Design"],
    ["balance-tlb only", "Not enough: both links send, but calls still queue behind uploads", "Design"],
    ["<b>balance-tlb + call priority</b>", "<b>Chosen</b>", "Measured: see section 4"],
])}
<p>Full comparison: {gh('docs/adr/C2-03-two-uplinks-share-load.md')}.</p>

<h2>3. The fix</h2>
<p>The change is two settings in the intent file {gh('C2/topology.yaml')}, checked by {gh('C2/c2-topology.yang')} before anything is built:</p>
<pre>  bond-mode: balance-tlb     # both uplinks send
  priority-traffic:          # traffic that goes first when an uplink is busy
    - name: startup-calls
      tenant: startup
      protocol: udp
      port: 5004</pre>
<ul>
<li>{gh('C2/build_network.py')} turns them into bond and <code>tc</code> commands: each uplink gets an <code>htb</code> scheduler limited to <code>uplink-mbps</code>, with a priority class guaranteed 10% of the link.</li>
<li>The classifier looks inside the VXLAN packet for UDP 5004 and checks VNI 100, so only the start-up's calls get priority.</li>
<li>The access-control layer builds the network with the same functions, so it gets the change without a copy.</li>
</ul>
<p><b>Applied through the pipeline:</b> the change was deployed by the safe change pipeline ({gh('C4/README.md')}, {gh('docs/adr/C4-01-gnmi-safe-change-pipeline.md', 'ADR C4-01')}). Starting from the old active-backup network, it validated the intent (CHECK), read the live settings with gNMI Get and listed 9 changes: three bonds from active-backup to balance-tlb and call priority on six uplinks (PLAN), sent them in one approved gNMI Set (APPLY), then read the settings again and confirmed IPv4, IPv6, tenant isolation and that the call used the priority queue (VERIFY). Log: {gh('C4/evidence/20261222-101617-919698Z/session.txt', 'session.txt')}.</p>
"""

def bottom_sections(before, after):
    """Nothing broke, automatic checks, the defect, limits, reflection and the evidence list."""
    files = ["01-validation.txt", "02-bonding-qos.txt", "03-udp-access.txt", "04-single-upload.txt",
             "05-multiple-uploads.txt", "06-failover.txt", "07-summary.txt", "08-call-only.txt"]
    evidence = [[esc(f), gh(str(BEFORE / f), "before"), gh(str(AFTER / f), "after")] for f in files]
    return f"""
<h2>5. Nothing else broke</h2>
<ul>
<li>All underlay and tenant tests still pass: 20/20 topology rules, 16/16 isolation tests, and at most 1 of 80 pings lost on a cable cut ({gh('C2/evidence/validation-tests.txt', 'validation-tests.txt')}, {gh('C2/evidence/isolation-bond.txt', 'isolation-bond.txt')}, {gh('C2/evidence/failover-bond.txt', 'failover-bond.txt')}). The one lost ping is expected: the bond checks each link every 100 ms (<code>miimon 100</code>) and pings are also sent every 100 ms, so at most one ping can be sent into the cut cable before the bond notices and moves its traffic. The same happened before the change.</li>
<li>Tenant access rules are unchanged: the start-up's UDP 5004 passes and the research tenant's is blocked ({gh(str(AFTER / '03-udp-access.txt'), '03-udp-access.txt')}).</li>
<li>Snapshots of every test before and after the change: {gh('C2/evidence/history/before-curveball')} and {gh('C2/evidence/history/after-curveball')}.</li>
</ul>

<h2>6. Automatic checks</h2>
{table(["Check", "Catches", "Result", "Evidence"], [
    [f"YANG rule in {gh('C2/c2-topology.yang')}: <code>bond-mode</code> must be balance-tlb, and UDP 5004 must be in <code>priority-traffic</code>",
     "Someone sets the bond back to active-backup, or removes the call priority",
     "Validation fails and nothing is built; five invalid topologies keep this tested on every run",
     f"{gh('C2/evidence/curveball-check-catches-active-backup.txt', 'curveball-check-catches-active-backup.txt')}, {gh('C2/tests/make_bad_tests.py', 'make_bad_tests.py')}"],
    [f"Failover test in {gh('C2/build_network.py')} <code>--failover</code>: after each repair, at least 90% of 64 test flows must be answered",
     "Load sharing lost after a cable repair (the defect below)",
     "With the old setting: 27/64 answered, test fails. Without it: 64/64",
     f"{gh('C2/evidence/failover-check-catches-primary.txt', 'failover-check-catches-primary.txt')} (made by {gh('C2/tests/demo_primary_bug.py', 'demo_primary_bug.py')})"],
])}

<h2>7. A defect found during verification</h2>
<ul>
<li><b>What happened:</b> in the first run after the change, eight uploads reached 182 Mbit/s before the cable cut but only 91 Mbit/s after the repair, and later rounds stayed at 91 ({gh('curveball/evidence/improved-primary-bug')}).</li>
<li><b>Cause:</b> the bond <code>primary</code> setting, which is right for active-backup. With balance-tlb, many flows stopped being delivered after the repair, although both uplinks still sent. This was confirmed by testing with and without the setting; the cause inside the kernel was not traced.</li>
<li><b>Fix:</b> a primary is now set only for active-backup. Every later run returned to about 180 Mbit/s after the repair, and the experiment now also checks that all eight uploads keep progressing after the repair.</li>
<li><b>Why the first test missed it:</b> the ping test only checked reachability. The failover test above now checks that flows are delivered.</li>
</ul>

<h2>8. Limits</h2>
<ul>
<li><b>Downloads are no faster:</b> balance-tlb spreads outgoing traffic only.</li>
<li><b>One upload is no faster:</b> one flow always uses one uplink; the gain needs several flows at once.</li>
<li><b>Call loss:</b> about 1% of call packets are lost while uploads run, before and after the fix, but none with the call alone. The uplinks report no drops and the call is already in the priority class, so the loss is not in the uplink queue. We did not measure where it does come from; our best explanation is CPU contention in the emulator under load.</li>
<li><b>Priority alone was not measured:</b> balance-tlb without call priority was not run separately, so how much of the jitter improvement comes from the priority class alone is not known.</li>
<li><b>The classifier</b> reads fixed byte positions, so it only works for VXLAN over an IPv4 underlay.</li>
<li><b>The baseline cannot be rerun on the current version:</b> the YANG rule rejects active-backup; use commit <code>c7d03ea</code>.</li>
</ul>

<h2>9. Reflection</h2>
<ul>
<li><b>Reproduce the real limit.</b> At 10 Gbit/s nothing filled up, so the problem was only measurable once a realistic uplink speed was modelled.</li>
<li><b>Test the recovery, not only the failure.</b> A setting that was right for one bond mode broke the other, and a reachability test missed it; the tests now check that traffic is delivered.</li>
<li><b>Report what did not improve.</b> The call loss was investigated rather than hidden; the call-only control showed when it happens and where it does not come from.</li>
</ul>

<h2>Evidence</h2>
<p>Experiment output, one folder per run (the summary is <code>07-summary.txt</code>):</p>
{table(["File", "Before", "After"], evidence)}
<p>Decision record: {gh('docs/adr/C2-03-two-uplinks-share-load.md')} · Underlay and tenants: {gh('C2/README.md')} · First investigation: {gh('curveball/evidence/README.md')}</p>
"""

def page():
    """The whole curveball page as one HTML string."""
    before, after = read_summary(BEFORE), read_summary(AFTER)
    results = table(["Measurement", "Before: active-backup", "After: balance-tlb + call priority"],
                    [[esc(a), esc(b), f"<b>{esc(c)}</b>"] for a, b, c in compare(before, after)])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Curveball: two uplinks, one busy</title><style>{CSS}{EXTRA_CSS}</style></head><body>
{nav('curveball')}
<h1>Curveball: two uplinks, one busy</h1>
<p class="meta">Group 12 · Teras Hub exercise · generated by {gh('curveball/make_page.py')} from {gh(str(BEFORE))} and {gh(str(AFTER))}</p>

{top_sections(before, after)}
<h2>4. Before and after</h2>
<p>Three rounds of each test, same 100 Mbit/s limit on every uplink. Speeds are medians; call numbers are the lowest to highest round.</p>
{results}
<h3>Every round</h3>
{round_tables(before, after)}
{bottom_sections(before, after)}
</body></html>
"""

if __name__ == "__main__":
    PAGE.parent.mkdir(parents=True, exist_ok=True)                   # make docs/curveball/ if it is not there
    PAGE.write_text(page(), encoding="utf-8", newline="\n")          # LF line ends, like the other pages
    print(f"[WROTE] {PAGE}")