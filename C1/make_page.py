"""
C1: generate the C1 web page from the intent, YANG schema, and test evidence.
"""

import datetime
import html
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

os.environ["TZ"] = "MYT-8"
if hasattr(time, "tzset"):
    time.tzset()

sys.path.insert(0, "docs")
from make_site import CSS, load_site, nav

INTENT_FILE = Path("C1/teras.yaml")
YANG_FILE = Path("C1/intent.yang")
OUT = Path("docs/c1/index.html")
EV = Path("C1/evidence")

EVIDENCE = [
    ("test-results.txt", "Positive and negative YANG validation test results")
]


def esc(text):
    return html.escape(str(text))


def read(name, folder=EV):
    p = folder / name
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def gate():
    """Refuse to publish if C1/teras.yaml fails YANG validation."""
    result = subprocess.run([sys.executable, "C1/validate.py", str(INTENT_FILE)])
    if result.returncode != 0:
        sys.exit("Validation failed: nothing was published.")


def table(headers, rows):
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def summary_line(text):
    m = re.search(r"Summary: (\d+) passed, (\d+) failed", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def mermaid_schema(intent):
    """Mermaid diagram showing the YANG intent model and current tenants."""
    site = intent["site"]
    lines = [
        "graph TB",
        f'  root["intent:teras-hub<br>Site: {site["name"]}<br>{site["ipv4-block"]} · {site["ipv6-block"]}"]',
        '  gate{{"C1/validate.py + yanglint<br>intent.yang (RFC 7950)"}}',
        "  gate -->|validates| root",
        '  subgraph tenants["tenant list (min 3, unique VNI, overlapping subnets allowed)"]',
    ]
    for t in intent["tenant"]:
        nid = re.sub(r"[^a-zA-Z0-9_]", "_", t["name"])
        lines.append(f'    t_{nid}["{t["name"]}<br>role: {t["role"]} · VNI {t["vni"]}<br>{t["subnet"]}"]')
        if t["role"] == "building":
            lines.append(f"    style t_{nid} fill:#fee2e2,stroke:#b91c1c")
        else:
            lines.append(f"    style t_{nid} fill:#dbeafe,stroke:#1d4ed8")
    lines.append("  end")
    lines.append('  subgraph policies["policy list (leafref to tenant, cross-tenant permit blocked)"]')
    for idx, p in enumerate(intent.get("policy", [])):
        port = f":{p['port']}" if "port" in p else ""
        lines.append(
            f'    p_{idx}["{p["name"]}<br>{p["source-tenant"]} -> {p["dest-tenant"]}<br>'
            f'{p["protocol"]}{port} · {p["action"]}"]'
        )
        color = "fill:#dcfce7,stroke:#15803d" if p["action"] == "permit" else "fill:#fef3c7,stroke:#b45309"
        lines.append(f"    style p_{idx} {color}")
    lines.append("  end")
    lines.append("  root --> tenants")
    lines.append("  root --> policies")
    return "\n".join(lines)


def cards_section(intent):
    val = summary_line(read("test-results.txt"))
    tenants = intent.get("tenant", [])
    policies = intent.get("policy", [])

    def card(title, value, note):
        return (
            f"<div class='card'><div class='id'>{esc(title)}</div>"
            f"<div class='big'>{value}</div>"
            f"<div class='who'>{esc(note)}</div></div>"
        )

    cards = [
        card("Tenants", str(len(tenants)), "2 overlapping tenants + building"),
        card("Policies", str(len(policies)), "cross-tenant permits blocked"),
        card("Schema", "YANG 1.1", "intent.yang + ietf-inet-types"),
    ]
    if val:
        cards.append(card("Validation tests", f"{val[0]} / {val[0] + val[1]} passed", "good accepted, bad rejected"))
    return f"<div class='cards'>{''.join(cards)}</div>"


def requirements_section():
    return table(["What the brief asks for C1", "Where it is shown"], [
        ["Desired network state stored as intent files in the repository",
         "<a href='#intent'>Site, tenants &amp; policies</a> (<code>C1/teras.yaml</code>)"],
        ["A YANG model checks the intent files",
         "<a href='#rules'>YANG schema rules</a> (<code>C1/intent.yang</code>)"],
        ["Wrong intent is rejected before reaching the network",
         "<a href='#evidence'>Validation evidence</a> (<code>C1/validate.py</code>)"],
    ])


def site_section(intent):
    s = intent["site"]
    return table(["Field", "Value", "YANG Rule"], [
        ["Site name", esc(s["name"]), "<code>string</code> (1..64 chars), mandatory"],
        ["IPv4 block", f"<code>{esc(s['ipv4-block'])}</code>", "<code>group-ipv4-prefix</code> inside <code>10.83.0.0/16</code> (/16–/32)"],
        ["IPv6 block", f"<code>{esc(s['ipv6-block'])}</code>", "<code>group-ipv6-prefix</code> inside <code>fd00:4883::/32</code> (/32–/128)"],
    ])


def tenants_section(intent):
    rows = []
    for t in intent.get("tenant", []):
        rows.append([
            f"<b>{esc(t['name'])}</b>",
            esc(t["role"]),
            f"<code>{esc(t['vni'])}</code>",
            f"<code>{esc(t['subnet'])}</code>",
            f"<code>{esc(t.get('ipv6-subnet', '-'))}</code>",
        ])
    return (
        "<p><code>startup</code> and <code>research</code> intentionally share <code>10.83.10.0/24</code> "
        "while kept separate by unique VNIs (<code>100</code> vs <code>200</code>). "
        "<code>building-systems</code> is tagged with <code>role: building</code>.</p>"
        + table(["Tenant", "Role", "VNI", "IPv4 Subnet", "IPv6 Subnet"], rows)
    )


def policies_section(intent):
    rows = []
    for p in intent.get("policy", []):
        cls = "res" if p["action"] == "permit" else "bad"
        rows.append([
            f"<code>{esc(p['name'])}</code>",
            esc(p["source-tenant"]),
            esc(p["dest-tenant"]),
            f"<code>{esc(p['protocol'])}</code>",
            f"<code>{esc(p.get('port', '-'))}</code>",
            f"<span class='{cls}'>{esc(p['action'])}</span>",
        ])
    return table(["Policy", "Source", "Destination", "Protocol", "Port", "Action"], rows)


def rules_section():
    return table(["Constraint", "YANG Statement", "What bad intent it blocks"], [
        ["Address block", "<code>pattern '10\\.83\\..../(1[6-9]|2[0-9]|3[0-2])'</code>", "Subnets outside <code>10.83.0.0/16</code> or broader than /16"],
        ["IPv6 block", "<code>pattern 'fd00:4883:.*/(3[2-9]|...|12[0-8])'</code>", "IPv6 prefixes outside <code>fd00:4883::/32</code>"],
        ["Minimum roles", "<code>must \"count(tenant[role = 'building']) &gt;= 1\"</code> &amp; <code>&gt;= 2</code> tenants", "Missing building systems or fewer than two tenants"],
        ["Unique overlays", "<code>unique \"vni\"</code>, <code>range \"1..16777215\"</code>", "Two tenants colliding on the same VNI"],
        ["Valid references", "<code>leafref</code> to <code>../../tenant/name</code>", "Policy referencing a nonexistent tenant name"],
        ["Building &amp; tenant isolation", "<code>must \"not(action = 'permit' and source-tenant != dest-tenant ...)\"</code>", "Any rule permitting cross-tenant traffic or access to building systems"],
        ["Port protocol guard", "<code>when \"../protocol = 'tcp' or ../protocol = 'udp'\"</code> + <code>range \"1..65535\"</code>", "Port numbers set on <code>icmp</code>/<code>any</code>, or port 0"],
    ])


def source_files_section():
    yaml_text = INTENT_FILE.read_text(encoding="utf-8", errors="replace")
    yang_text = YANG_FILE.read_text(encoding="utf-8", errors="replace")
    return (
        f"<details><summary><b>{esc(INTENT_FILE)}</b> (current desired state)</summary>"
        f"<pre>{esc(yaml_text)}</pre></details>"
        f"<details><summary><b>{esc(YANG_FILE)}</b> (YANG 1.1 schema)</summary>"
        f"<pre>{esc(yang_text)}</pre></details>"
    )


def evidence_section():
    parts = []
    for name, what in EVIDENCE:
        text = read(name)
        if not text:
            continue
        lines = text.splitlines()
        results = [ln.strip() for ln in lines if ln.startswith(("=== Summary", "[PASS]", "[REJECTED]"))]
        if len(results) > 4:
            results = [ln for ln in results if ln.startswith("=== Summary")] or results[:3]
        shown = "".join(f"<br><span class='res'>{esc(r)}</span>" for r in results)
        parts.append(
            f"<details><summary><b>{esc(name)}</b>: {esc(what)}{shown}</summary>"
            f"<pre>{esc(text)}</pre></details>"
        )
    return "".join(parts)


def adr_section(repo):
    items = ""
    for p in sorted(Path("docs/adr").glob("C1-*.md")):
        title = p.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
        items += f"<li><a href='{repo}/blob/main/{p.as_posix()}'>{esc(title)}</a></li>"
    return f"<ul>{items}</ul>" if items else "<p>No C1 decision records yet.</p>"


def main():
    gate()
    site = load_site()
    with open(INTENT_FILE, "r", encoding="utf-8") as f:
        intent = yaml.safe_load(f)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M MYT")

    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>C1 · Intent with a schema · {esc(site['title'])}</title><style>{CSS}</style></head><body>
{nav('c1')}
<h1>C1 · Intent with a schema</h1>
<p class="meta">Owner JakeJakeeee · generated {esc(now)} from <code>{esc(INTENT_FILE)}</code> + <code>{esc(YANG_FILE)}</code>
after the gate passed · <a href="{esc(site['repository'])}/tree/main/C1">C1 folder</a></p>
<p>Desired network state for Teras Hub declared in YAML and validated against a YANG 1.1 schema before any change can reach the network.</p>
{cards_section(intent)}

<h2>What the brief asks, and where it is shown</h2>
{requirements_section()}

<h2>Intent model overview</h2>
<p>Generated from <code>{esc(INTENT_FILE)}</code> every time this page is built.</p>
<pre class="mermaid">{esc(mermaid_schema(intent))}</pre>

<h2 id="intent">Site allocation</h2>
{site_section(intent)}

<h2>Tenants</h2>
{tenants_section(intent)}

<h2>Policies</h2>
{policies_section(intent)}

<h2 id="rules">YANG validation rules</h2>
{rules_section()}

<h2>Source files</h2>
{source_files_section()}

<h2>How to rebuild and verify</h2>
<pre>python3 C1/validate.py C1/teras.yaml    # validate the live intent file
bash C1/run_tests.sh                    # run positive and negative schema tests
python3 C1/make_page.py                 # generate docs/c1/index.html
python3 docs/make_site.py               # rebuild docs/index.html</pre>

<h2 id="evidence">Evidence</h2>
<p>Raw validation output saved from the container. Click to open.</p>
{evidence_section()}

<h2 id="decisions">Decisions</h2>
{adr_section(site['repository'])}
<script type="module">
import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
mermaid.initialize({{ startOnLoad: true }});
</script>
</body></html>
"""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page, encoding="utf-8", newline="\n")
    print(f"[WROTE] {OUT}")


if __name__ == "__main__":
    main()