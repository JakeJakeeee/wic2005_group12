"""
C2: generate the C2 web page from the intent.
"""

import datetime
import html
import os
import re
import subprocess
import sys
import time
from pathlib import Path


os.environ["TZ"] = "MYT-8"            # Malaysia time (UTC+8); the container clock is UTC
time.tzset()


sys.path.insert(0, "C2")
sys.path.insert(0, "docs")
from build_network import (INTENT_FILE, TOPOLOGY_FILE, load_yaml, make_plan,  
                           tenant_commands, underlay_commands)
from make_site import CSS, load_site, nav                                       

OUT = Path("docs/c2/index.html")
DIAGRAM = Path("docs/design-c2.svg")
EV = Path("C2/evidence")
BACKUP = "bond"                       # the mechanism we chose (ADR C2-01)

# file, what it shows.
EVIDENCE = [
    ("validation-tests.txt", "The topology rules: the good file passes, every bad file is rejected for its own reason"),
    ("gate.txt", "A wrong topology is stopped by the gate and nothing is built"),
    ("isolation-bond.txt", "Isolation on the final design (2 switches, bond)"),
    ("vxlan-demo.txt", "Traffic really goes through VXLAN: VTEP off = no reach, on = reach"),
    ("failover-bond.txt", "Backup path with the bond: one cable pulled on each side"),
    ("failover-static.txt", "Backup path with static routes, the option we compared against"),
    ("mtu-bond.txt", "Why the underlay MTU must be above 1500: the black hole"),
    ("isolation.txt", "First build (1 switch): the same isolation tests"),
    ("mtu.txt", "First build (1 switch): the same MTU demo"),
]


def esc(text):
    return html.escape(str(text))


def read(name, folder=EV):
    p = folder / name
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def gate():
    """Same gate as the build: refuse to publish a design that would be rejected."""
    result = subprocess.run([sys.executable, "C2/validate.py", TOPOLOGY_FILE])
    if result.returncode != 0:
        sys.exit("Validation failed: nothing was published.")


def table(headers, rows):
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


# reading results out of the evidence files 
def summary_line(text):
    """'9 passed, 0 failed' from '=== Summary: 9 passed, 0 failed ==='."""
    m = re.search(r"Summary: (\d+) passed, (\d+) failed", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def failover_results(text):
    """[(case, lost, sent, survived, repaired), ...] from the failover summary."""
    out = []
    for m in re.finditer(r"^(F\d \w+ cable): lost (\d+)/(\d+) pings .*?survives cable cut: (YES|NO), "
                         r"after repair: (OK|BROKEN)", text, re.M):
        out.append((m.group(1), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5)))
    return out


def mtu_sections(text):
    """{section number: packet loss %} for each '=== N. ...' block of the MTU demo."""
    out = {}
    for m in re.finditer(r"=== (\d)\. .*?===(.*?)(?==== \d\.|\Z)", text, re.S):
        loss = re.search(r"(\d+)% packet loss", m.group(2))
        if loss:
            out[int(m.group(1))] = int(loss.group(1))
    return out


# topology diagram, drawn from the intent (like the lab pages) 
"""TENANT_COLORS = ["fill:#dbeafe,stroke:#1d4ed8", "fill:#ffedd5,stroke:#c2410c",
                 "fill:#dcfce7,stroke:#15803d", "fill:#ede9fe,stroke:#6d28d9"]
BUILDING_COLOR = "fill:#fee2e2,stroke:#b91c1c"
"""

TENANT_STYLES = [
    ("#dbeafe", "#1d4ed8"),  # blue (startup)
    ("#ffedd5", "#c2410c"),  # orange (research)
    ("#dcfce7", "#15803d"),  # green
    ("#ede9fe", "#6d28d9"),  # violet
]
BUILDING_STYLE = ("#fee2e2", "#b91c1c")  # red (building-systems)


def topology_diagram(intent, topo, plan):
    """Inline SVG topology rebuilt from intent and topology files."""
    sws = plan["switches"]
    hvs = topo["hypervisor"]
    u = topo["underlay"]

    # Tenant colors and VNIs
    t_style, vni, idx = {}, {}, 0
    for t in intent["tenant"]:
        vni[t["name"]] = t["vni"]
        if t["role"] == "building":
            t_style[t["name"]] = BUILDING_STYLE
        else:
            t_style[t["name"]] = TENANT_STYLES[idx % len(TENANT_STYLES)]
            idx += 1

    # Layout constants
    ep_w, ep_h, ep_gap = 154, 82, 12  
    hv_w, hv_h = 166, 54
    sw_w, sw_h = 68, 36
    pad_x = 14
    ul_y, ul_h = 12, 98
    sw_y = 54
    hv_y = 205
    ep_y = 335
    total_h = ep_y + ep_h + 14

    # Group endpoints under each hypervisor in declaration order
    hv_eps = {hv["name"]: [] for hv in hvs}
    for ep, e in plan["eps"].items():
        hv_eps.setdefault(e["hv"], []).append((ep, e))

    ep_list = [item for hv in hvs for item in hv_eps[hv["name"]]]
    n_eps = max(len(ep_list), 1)
    total_w = max(2 * pad_x + n_eps * ep_w + (n_eps - 1) * ep_gap, 680)

    # Bottom tier X positions (endpoints)
    ep_cx = {}
    for i, (ep, _) in enumerate(ep_list):
        ep_cx[ep] = pad_x + i * (ep_w + ep_gap) + ep_w / 2

    # Middle tier X positions (each hypervisor centered over its endpoints)
    hv_cx = {}
    for i, hv in enumerate(hvs):
        members = hv_eps[hv["name"]]
        if members:
            hv_cx[hv["name"]] = sum(ep_cx[ep] for ep, _ in members) / len(members)
        else:
            hv_cx[hv["name"]] = (i + 1) * total_w / (len(hvs) + 1)

    # Top tier X positions: place each switch equidistant in the gaps between hypervisors
    hv_centers = [hv_cx[hv["name"]] for hv in hvs]
    sw_cx = {}
    if len(sws) == 1:
        sw_cx[sws[0]] = sum(hv_centers) / len(hv_centers)
    elif len(sws) == len(hv_centers) - 1:
        for i, sw in enumerate(sws):
            sw_cx[sw] = (hv_centers[i] + hv_centers[i + 1]) / 2
    else:
        left, right = hv_centers[0], hv_centers[-1]
        for i, sw in enumerate(sws):
            sw_cx[sw] = left + (right - left) * (i + 0.5) / len(sws)

    ul_pad = 110
    ul_x = min(sw_cx.values()) - sw_w / 2 - ul_pad
    ul_w = (max(sw_cx.values()) + sw_w / 2 + ul_pad) - ul_x
    ul_center_x = ul_x + ul_w / 2

    svg = [
        f'<svg viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        f'style="width:100%;height:auto;display:block;margin:0.5rem auto;" '
        f'role="img" aria-label="Network topology diagram">',
        "<style>"
        ".lbl{font-family:system-ui,-apple-system,sans-serif;text-anchor:middle;fill:#1f2937}"
        ".b{font-weight:600;font-size:12px}"
        ".s{font-size:11px;fill:#374151}"
        ".xs{font-size:10.5px;fill:#374151}"
        "</style>",
    ]

    # 1. Yellow underlay box + switches
    svg.append(
        f'<rect x="{ul_x:.1f}" y="{ul_y}" width="{ul_w:.1f}" height="{ul_h}" rx="4" '
        f'fill="#fefce8" stroke="#ca8a04" stroke-width="1.3"/>'
    )
    svg.append(
        f'<text x="{ul_center_x:.1f}" y="{ul_y + 22}" class="lbl s">'
        f'underlay {esc(u["network"])} · MTU {esc(u["mtu"])}</text>'
    )

    if BACKUP == "bond" and len(sws) > 1:
        for a, b in zip(sws, sws[1:]):
            x1, x2 = sw_cx[a] + sw_w / 2, sw_cx[b] - sw_w / 2
            mid_y = sw_y + sw_h / 2
            svg.append(
                f'<line x1="{x1:.1f}" y1="{mid_y:.1f}" '
                f'x2="{x2:.1f}" y2="{mid_y:.1f}" '
                f'stroke="#1f2937" stroke-width="1.8"/>'
            )

    for sw in sws:
        sx = sw_cx[sw] - sw_w / 2
        svg.append(
            f'<rect x="{sx:.1f}" y="{sw_y}" width="{sw_w}" height="{sw_h}" rx="3" '
            f'fill="#ede9fe" stroke="#7c3aed" stroke-width="1.2"/>'
        )
        for inset in (6, sw_w - 6):
            svg.append(
                f'<line x1="{sx + inset:.1f}" y1="{sw_y}" x2="{sx + inset:.1f}" y2="{sw_y + sw_h}" '
                f'stroke="#7c3aed" stroke-width="1"/>'
            )
        svg.append(f'<text x="{sw_cx[sw]:.1f}" y="{sw_y + 22}" class="lbl b">{esc(sw)}</text>')

    # 2. Straight lines from switches to hypervisors (solid = active, dashed = backup)
    for hv in hvs:
        hx = hv_cx[hv["name"]]
        for k, sw in enumerate(hv["uplink"]):
            if sw not in sw_cx:
                continue
            sx = sw_cx[sw]
            tx = hx + (-12 if k == 0 else 12)
            dash = "" if k == 0 or u.get("bond-mode") == "balance-tlb" else ' stroke-dasharray="4 3"'
            stroke = "#374151" if k == 0 or u.get("bond-mode") == "balance-tlb" else "#6b7280"
            svg.append(
                f'<line x1="{sx:.1f}" y1="{sw_y + sw_h}" x2="{tx:.1f}" y2="{hv_y}" '
                f'stroke="{stroke}" stroke-width="1.3"{dash}/>'
            )

    # 3. Hypervisor-to-endpoint lines matching Picture 1:
    #    spread start points along the hypervisor bottom edge + single gentle arch landing vertically
    for hv in hvs:
        hx = hv_cx[hv["name"]]
        hy = hv_y + hv_h
        ctrl_y = hy + (ep_y - hy) * 0.45
        max_offset = hv_w * 0.32
        for ep, _ in hv_eps[hv["name"]]:
            ex = ep_cx[ep]
            start_x = hx + max(-max_offset, min(max_offset, (ex - hx) * 0.32))
            svg.append(
                f'<path d="M {start_x:.1f},{hy} Q {ex:.1f},{ctrl_y:.1f} {ex:.1f},{ep_y}" '
                f'fill="none" stroke="#374151" stroke-width="1.3"/>'
            )

    # 4. Hypervisor boxes
    for hv in hvs:
        name = hv["name"]
        hx = hv_cx[name] - hv_w / 2
        loc = f' · {hv["location"]}' if hv.get("location") else ""
        svg.append(
            f'<rect x="{hx:.1f}" y="{hv_y}" width="{hv_w}" height="{hv_h}" rx="4" '
            f'fill="#ede9fe" stroke="#7c3aed" stroke-width="1.2"/>'
        )
        svg.append(
            f'<text x="{hv_cx[name]:.1f}" y="{hv_y + 22}" class="lbl b">'
            f'{esc(name + loc)}</text>'
        )
        svg.append(
            f'<text x="{hv_cx[name]:.1f}" y="{hv_y + 40}" class="lbl s">'
            f'bond0 {esc(hv["underlay-ip"])}</text>'
        )

    # 5. Color-coded tenant endpoint boxes
    for ep, e in ep_list:
        fill, stroke = t_style.get(e["tenant"], ("#f3f4f6", "#4b5563"))
        ex = ep_cx[ep] - ep_w / 2
        svg.append(
            f'<rect x="{ex:.1f}" y="{ep_y}" width="{ep_w}" height="{ep_h}" rx="6" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.3"/>'
        )
        svg.append(f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 20}" class="lbl b">{esc(ep)}</text>')
        svg.append(f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 37}" class="lbl s">{esc(e["ip"])}</text>')
        svg.append(f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 53}" class="lbl xs">{esc(e["ipv6"])}</text>')   # IPv6 under the IPv4
        svg.append(
            f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 70}" class="lbl xs">'
            f'{esc(e["tenant"])} · VNI {esc(vni[e["tenant"]])}</text>'
        )

    svg.append("</svg>")
    return "\n".join(svg)
    """Inline SVG topology rebuilt from intent and topology files."""
    sws = plan["switches"]
    hvs = topo["hypervisor"]
    u = topo["underlay"]

    # Tenant colors and VNIs
    t_style, vni, idx = {}, {}, 0
    for t in intent["tenant"]:
        vni[t["name"]] = t["vni"]
        if t["role"] == "building":
            t_style[t["name"]] = BUILDING_STYLE
        else:
            t_style[t["name"]] = TENANT_STYLES[idx % len(TENANT_STYLES)]
            idx += 1

    # Layout constants
    ep_w, ep_h, ep_gap = 154, 66, 12
    hv_w, hv_h = 166, 54
    sw_w, sw_h = 68, 36
    pad_x = 14
    ul_y, ul_h = 12, 98
    sw_y = 54
    hv_y = 205
    ep_y = 335
    total_h = ep_y + ep_h + 14

    # Group endpoints under each hypervisor in declaration order
    hv_eps = {hv["name"]: [] for hv in hvs}
    for ep, e in plan["eps"].items():
        hv_eps.setdefault(e["hv"], []).append((ep, e))

    ep_list = [item for hv in hvs for item in hv_eps[hv["name"]]]
    n_eps = max(len(ep_list), 1)
    total_w = max(2 * pad_x + n_eps * ep_w + (n_eps - 1) * ep_gap, 680)

    # Bottom tier X positions (endpoints)
    ep_cx = {}
    for i, (ep, _) in enumerate(ep_list):
        ep_cx[ep] = pad_x + i * (ep_w + ep_gap) + ep_w / 2

    # Middle tier X positions (each hypervisor centered over its endpoints)
    hv_cx = {}
    for i, hv in enumerate(hvs):
        members = hv_eps[hv["name"]]
        if members:
            hv_cx[hv["name"]] = sum(ep_cx[ep] for ep, _ in members) / len(members)
        else:
            hv_cx[hv["name"]] = (i + 1) * total_w / (len(hvs) + 1)

    # Top tier X positions (switches evenly centered inside the underlay box)
    sw_cx = {}
    if len(sws) == 1:
        sw_cx[sws[0]] = total_w / 2
    else:
        span = total_w * 0.30
        for i, sw in enumerate(sws):
            sw_cx[sw] = (total_w / 2 - span / 2) + i * (span / (len(sws) - 1))

    ul_x = min(sw_cx.values()) - sw_w / 2 - 140
    ul_w = (max(sw_cx.values()) + sw_w / 2 + 140) - ul_x

    svg = [
        f'<svg viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        f'style="width:100%;height:auto;display:block;margin:0.5rem auto;" '
        f'role="img" aria-label="Network topology diagram">',
        "<style>"
        ".lbl{font-family:system-ui,-apple-system,sans-serif;text-anchor:middle;fill:#1f2937}"
        ".b{font-weight:600;font-size:12px}"
        ".s{font-size:11px;fill:#374151}"
        ".xs{font-size:10.5px;fill:#374151}"
        "</style>",
    ]

    # 1. Yellow underlay box + switches
    svg.append(
        f'<rect x="{ul_x:.1f}" y="{ul_y}" width="{ul_w:.1f}" height="{ul_h}" rx="4" '
        f'fill="#fefce8" stroke="#ca8a04" stroke-width="1.3"/>'
    )
    svg.append(
        f'<text x="{total_w / 2:.1f}" y="{ul_y + 22}" class="lbl s">'
        f'underlay {esc(u["network"])} · MTU {esc(u["mtu"])}</text>'
    )

  

    for sw in sws:
        sx = sw_cx[sw] - sw_w / 2
        svg.append(
            f'<rect x="{sx:.1f}" y="{sw_y}" width="{sw_w}" height="{sw_h}" rx="3" '
            f'fill="#ede9fe" stroke="#7c3aed" stroke-width="1.2"/>'
        )
        for inset in (6, sw_w - 6):
            svg.append(
                f'<line x1="{sx + inset:.1f}" y1="{sw_y}" x2="{sx + inset:.1f}" y2="{sw_y + sw_h}" '
                f'stroke="#7c3aed" stroke-width="1"/>'
            )
        svg.append(f'<text x="{sw_cx[sw]:.1f}" y="{sw_y + 22}" class="lbl b">{esc(sw)}</text>')

    # 2. Straight lines from switches to hypervisors (solid = active, dashed = backup)
    for hv in hvs:
        hx = hv_cx[hv["name"]]
        for k, sw in enumerate(hv["uplink"]):
            if sw not in sw_cx:
                continue
            sx = sw_cx[sw] + (-6 if k == 0 else 6)
            tx = hx + (-10 if k == 0 else 10)
            dash = "" if k == 0 or u.get("bond-mode") == "balance-tlb" else ' stroke-dasharray="4 3"'
            stroke = "#374151" if k == 0 or u.get("bond-mode") == "balance-tlb" else "#6b7280"
            svg.append(
                f'<line x1="{sx:.1f}" y1="{sw_y + sw_h}" x2="{tx:.1f}" y2="{hv_y}" '
                f'stroke="{stroke}" stroke-width="1.3"{dash}/>'
            )

    # 3. Curved lines from hypervisors to endpoints
    for hv in hvs:
        hx = hv_cx[hv["name"]]
        hy = hv_y + hv_h
        mid_y = (hy + ep_y) / 2
        for ep, _ in hv_eps[hv["name"]]:
            ex = ep_cx[ep]
            svg.append(
                f'<path d="M {hx:.1f},{hy} C {hx:.1f},{mid_y:.1f} {ex:.1f},{mid_y:.1f} {ex:.1f},{ep_y}" '
                f'fill="none" stroke="#374151" stroke-width="1.3"/>'
            )

    # 4. Hypervisor boxes
    for hv in hvs:
        name = hv["name"]
        hx = hv_cx[name] - hv_w / 2
        loc = f' · {hv["location"]}' if hv.get("location") else ""
        svg.append(
            f'<rect x="{hx:.1f}" y="{hv_y}" width="{hv_w}" height="{hv_h}" rx="4" '
            f'fill="#ede9fe" stroke="#7c3aed" stroke-width="1.2"/>'
        )
        svg.append(
            f'<text x="{hv_cx[name]:.1f}" y="{hv_y + 22}" class="lbl b">'
            f'{esc(name + loc)}</text>'
        )
        svg.append(
            f'<text x="{hv_cx[name]:.1f}" y="{hv_y + 40}" class="lbl s">'
            f'bond0 {esc(hv["underlay-ip"])}</text>'
        )

    # 5. Color-coded tenant endpoint boxes
    for ep, e in ep_list:
        fill, stroke = t_style.get(e["tenant"], ("#f3f4f6", "#4b5563"))
        ex = ep_cx[ep] - ep_w / 2
        svg.append(
            f'<rect x="{ex:.1f}" y="{ep_y}" width="{ep_w}" height="{ep_h}" rx="6" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.3"/>'
        )
        svg.append(f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 20}" class="lbl b">{esc(ep)}</text>')
        svg.append(f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 37}" class="lbl s">{esc(e["ip"])}</text>')
        svg.append(
            f'<text x="{ep_cx[ep]:.1f}" y="{ep_y + 54}" class="lbl xs">'
            f'{esc(e["tenant"])} · VNI {esc(vni[e["tenant"]])}</text>'
        )

    svg.append("</svg>")
    return "\n".join(svg)


# page sections
def cards_section():
    iso = summary_line(read("isolation-bond.txt"))
    val = summary_line(read("validation-tests.txt"))
    fo = failover_results(read("failover-bond.txt"))
    gate_hits = read("gate.txt").count("nothing was built")

    def card(title, value, note):
        return f"<div class='card'><div class='id'>{esc(title)}</div><div class='big'>{value}</div><div class='who'>{esc(note)}</div></div>"

    cards = []
    if iso:
        cards.append(card("Isolation", f"{iso[0]} / {iso[0] + iso[1]} passed", "tenants cannot reach each other"))
    if fo:
        worst = max(r[1] for r in fo)
        cards.append(card("Failover (bond)", f"{worst} / {fo[0][2]} lost", "one cable pulled, on either side"))
    if gate_hits:
        cards.append(card("Gate", f"{gate_hits} / {gate_hits} stopped", "wrong topologies, nothing built"))
    if val:
        cards.append(card("Topology rules", f"{val[0]} / {val[0] + val[1]} passed", "schema and address checks"))
    return f"<div class='cards'>{''.join(cards)}</div>"


def requirements_section():
    return table(["What the brief asks for C2", "Where it is shown"], [
        ["An emulated building network with a backup path",
         "<a href='#underlay'>Underlay</a>, <a href='#backup'>bond vs static</a>"],
        ["Each tenant in its own overlay, even with shared addresses",
         "<a href='#tenants'>Tenants</a>; isolation tests T4, T5, T8 (IPv4) and T13, T14 (IPv6)"],
        ["A test that proves tenants can't reach each other",
         "<code>isolation-bond.txt</code>; tests T6, T7 (IPv4) and T15, T16 (IPv6), even with a faked building address"],
    ])


def underlay_section(topo, plan):
    u = topo["underlay"]
    rows = [[esc(hv["name"]), esc(hv.get("location", "")), f"<code>{esc(hv['underlay-ip'])}</code>",
             esc(", ".join(hv["uplink"]))] for hv in topo["hypervisor"]]
    return (f"<p>Underlay <code>{esc(u['network'])}</code>, MTU {esc(u['mtu'])}, switches "
            f"{esc(', '.join(plan['switches']))} joined by one cable. Each hypervisor's two uplinks form one "
            f"<code>bond0</code> ({esc(u.get('bond-mode', 'active-backup'))}, link checked every 100 ms"
            f"{', each uplink limited to ' + esc(u['uplink-mbps']) + ' Mbit/s' if u.get('uplink-mbps') else ''}).</p>"
            + table(["Hypervisor", "Location", "VTEP IP", "Uplinks"], rows))


def tenants_section(intent, plan):
    parts = ["<p>startup and research use the same addresses on purpose; each tenant is its own VXLAN "
             "overlay (VNI). The MAC is 02:&lt;VNI&gt;:00:&lt;last IP byte&gt;, so a MAC shows its tenant.</p>"]
    for t in intent["tenant"]:
        rows = [[esc(ep), esc(e["hv"]), f"<code>{esc(e['ip'])}</code>", f"<code>{esc(e['ipv6'])}</code>",
                 f"<code>{esc(e['mac'])}</code>"]                                    # one row per endpoint, now with IPv6
                for ep, e in plan["eps"].items() if e["tenant"] == t["name"]]
        parts.append(f"<h3>{esc(t['name'])} · VNI {esc(t['vni'])} · <code>{esc(t['subnet'])}</code>"
                     f" · <code>{esc(t['ipv6-subnet'])}</code>"                       # the tenant's IPv6 subnet too
                     f" · role {esc(t['role'])}</h3>"
                     + table(["Endpoint", "On", "IPv4", "IPv6", "MAC"], rows))       # column headers match the rows
    return "".join(parts)


def backup_section():
    rows = []
    for mode, name in (("bond", "failover-bond.txt"), ("static", "failover-static.txt")):
        for case, lost, sent, survived, repaired in failover_results(read(name)):
            cls = "res" if survived == "YES" else "bad"
            rows.append([esc(mode), esc(case), f"<span class='{cls}'>{lost} / {sent}</span>",
                         f"<span class='{cls}'>{esc(survived)}</span>", esc(repaired)])
    if not rows:
        return "<p>No failover evidence yet.</p>"
    return ("<p>st1 pings st2 every 0.1 s for 8 s; after 2 s one cable is pulled. "
            "F1 = st1's own hypervisor loses sw1, F2 = st2's hypervisor loses sw1.</p>"
            + table(["Backup", "Case", "Pings lost", "Works with cable down", "After repair"], rows)
            + "<p>Static routes fail because only the hypervisor that lost its cable moves to sw2; the "
              "other end keeps sending into the dead port. With the bond the IP and MAC never change. "
              "Decision: <a href='#decisions'>C2-01</a>.</p>")


def mtu_section():
    s = mtu_sections(read("mtu-bond.txt") or read("mtu.txt"))
    if not s:
        return "<p>No MTU evidence yet.</p>"
    plan = [(1, "9000", "small (100 bytes)"), (2, "9000", "full size (1500 bytes)"),
            (4, "1500", "small (100 bytes)"), (5, "1500", "full size (1500 bytes)"),
            (6, "9000 again", "full size (1500 bytes)")]
    rows = []
    for n, mtu, size in plan:
        if n in s:
            ok = s[n] == 0
            rows.append([esc(mtu), esc(size),
                         f"<span class='{'res' if ok else 'bad'}'>{'works' if ok else f'{s[n]}% lost'}</span>"])
    return ("<p>Tenants send 1500-byte packets; VXLAN adds 50 bytes. We lowered only the switch ports.</p>"
            + table(["Switch port MTU", "Ping", "Result"], rows)
            + "<p>Small pings still work, so the network looks fine, while full-size packets are dropped "
              "without any error: an MTU black hole. The schema rejects an underlay MTU below 1550. "
              "Decision: <a href='#decisions'>C2-02</a>.</p>")


def commands_section(plan):
    parts = []
    for hv in plan["hvs"]:
        hosted = sorted({e["tenant"] for e in plan["eps"].values() if e["hv"] == hv})
        cmds = underlay_commands(plan, hv)
        for t in hosted:
            cmds += tenant_commands(plan, hv, t)
        parts.append(f"<details><summary>{esc(hv)} ({esc(plan['hvs'][hv]['ip'])}): "
                     f"{len(cmds)} commands, tenants {esc(', '.join(hosted))}</summary>"
                     f"<pre>{esc(chr(10).join(cmds))}</pre></details>")
    return "".join(parts)


def evidence_section():
    parts = []
    for name, what in EVIDENCE:
        text = read(name)
        if not text:
            continue
        lines = text.splitlines()
        results = [ln.strip() for ln in lines
                   if ln.startswith(("=== Summary", "F1 local cable:", "F2 remote cable:"))]
        if not results and "nothing was built" in text:
            results = ["Validation failed: nothing was built."]
        shown = "".join(f"<br><span class='res'>{esc(r)}</span>" for r in results)
        parts.append(f"<details><summary><b>{esc(name)}</b>: {esc(what)}{shown}</summary>"
                     f"<pre>{esc(text)}</pre></details>")
    return "".join(parts)


def history_section():
    """One row per snapshot kept with 'bash C2/refresh.sh --keep <name>'."""
    hist = EV / "history"
    rows = []
    snaps = sorted((d for d in hist.iterdir() if d.is_dir()), key=lambda d: read("info.txt", d)) \
        if hist.exists() else []
    for d in snaps:
        info = dict(ln.split(": ", 1) for ln in read("info.txt", d).splitlines() if ": " in ln)
        iso = summary_line(read("isolation-bond.txt", d))
        val = summary_line(read("validation-tests.txt", d))
        fo = failover_results(read("failover-bond.txt", d))
        rows.append([f"<b>{esc(d.name)}</b>", esc(info.get("date", "")), f"<code>{esc(info.get('commit', ''))}</code>",
                     f"{iso[0]}/{sum(iso)}" if iso else "-",
                     " · ".join(f"{r[1]}/{r[2]}" for r in fo) if fo else "-",
                     f"{val[0]}/{sum(val)}" if val else "-",
                     f"<code>{esc(d.as_posix())}/</code>"])
    if not rows:
        return ("<p>No snapshots yet. Keep one with <code>bash C2/refresh.sh --keep &lt;name&gt;</code> "
                "at moments worth comparing later.</p>")
    return ("<p>Snapshots kept with <code>bash C2/refresh.sh --keep &lt;name&gt;</code>, oldest first.</p>"
            + table(["Snapshot", "Date", "Commit", "Isolation", "Failover lost (F1 · F2)",
                     "Topology rules", "Files"], rows))


def adr_section(repo):
    items = ""
    for p in sorted(Path("docs/adr").glob("C2-*.md")):
        title = p.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
        items += f"<li><a href='{repo}/blob/main/{p.as_posix()}'>{esc(title)}</a></li>"
    return f"<ul>{items}</ul>" if items else "<p>No C2 decision records yet.</p>"


def main():
    gate()
    site = load_site()
    intent = load_yaml(INTENT_FILE)
    topo = load_yaml(TOPOLOGY_FILE)
    plan = make_plan(intent, topo, BACKUP)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M MYT")
    # the hand-drawn one-page overview (for the design review) is optional
    overview = (f"<details><summary>One-page design overview (docs/design-c2.svg)</summary>"
                f"<div class='diagram'>{DIAGRAM.read_text(encoding='utf-8')}</div></details>"
                if DIAGRAM.exists() else "")

    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>C2 · Underlay and tenants · {esc(site['title'])}</title><style>{CSS}</style></head><body>
{nav('c2')}
<h1>C2 · Underlay and tenants</h1>
<p class="meta">Owner kqkq2004 · generated {esc(now)} from <code>{esc(INTENT_FILE)}</code> + <code>{esc(TOPOLOGY_FILE)}</code>
after the gate passed · <a href="{esc(site['repository'])}/tree/main/C2">C2 folder</a></p>
<p>An emulated building network with a backup path, and three tenants in their own dual-stack (IPv4 + IPv6)
VXLAN overlays, two of them sharing the same addresses in both.</p>
{cards_section()}

<h2>What the brief asks, and where it is shown</h2>
{requirements_section()}

<h2>Topology</h2>
<p>Drawn from <code>{esc(TOPOLOGY_FILE)}</code> and <code>{esc(INTENT_FILE)}</code> every time this page is made.
Solid line = uplink that sends traffic, dotted = uplink that only waits for a failure (active-backup), double line = sw1-sw2 cable.</p>
{topology_diagram(intent, topo, plan)}

{overview}

<h2 id="underlay">Underlay</h2>
{underlay_section(topo, plan)}

<h2 id="tenants">Tenants and endpoints</h2>
{tenants_section(intent, plan)}

<h2 id="backup">Backup path: bond vs static routes</h2>
{backup_section()}

<h2 id="mtu">MTU</h2>
{mtu_section()}

<h2>How to rebuild it</h2>
<pre>bash C2/run_tests.sh                                    # check the topology rules
python3 C2/build_network.py --test                      # build from the intent, isolation tests
python3 C2/build_network.py --failover                  # pull a cable on each side, measure
python3 C2/build_network.py --backup static --failover  # the option we compared against
bash C2/refresh.sh                                      # all of the above + this page
bash C2/refresh.sh --keep &lt;name&gt;                       # ...and keep a snapshot in History</pre>

<h2>Commands the build runs on each hypervisor</h2>
{commands_section(plan)}

<h2>Evidence</h2>
<p>Raw output from our own network, saved with <code>tee</code>. Click to open.</p>
{evidence_section()}

<h2 id="history">History</h2>
{history_section()}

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