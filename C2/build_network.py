"""
- underlay: TWO switches; every hv has one uplink to each (backup path).
  --backup bond  : the two uplinks form one Linux bond (bond-mode in topology.yaml), sw1-sw2 linked
  --backup static: VTEP IP on lo, main route via sw1 (metric 10),
                   backup route via sw2 (metric 20)
- every hypervisor is a VTEP: per tenant, a Linux bridge + a VXLAN device
- every endpoint is a Mininet host plugged into its hypervisor
"""

import ipaddress
import re
import subprocess
import sys
import time

import yaml
from mininet.cli import CLI
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.nodelib import LinuxBridge

INTENT_FILE = "C1/teras.yaml"
TOPOLOGY_FILE = "C2/topology.yaml"
TENANT_MTU = 1500           # every tenant device uses a normal 1500-byte MTU
BACKUP_MODES = ("bond", "static")


# 1. Gate: validate before building anything
def gate(topology_file):
    """Run C2/validate.py, which runs C1's check first. Stop if it fails."""
    result = subprocess.run([sys.executable, "C2/validate.py", topology_file])
    if result.returncode == 1:
        sys.exit("Validation failed: nothing was built.")
    if result.returncode != 0:
        print("[ERROR] Could not run validation. Build cancelled.", file=sys.stderr)
        sys.exit(2)


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# 2. Plan: work out every name, IP, VNI and MAC from the two files
def make_plan(intent, topo, backup):
    """Return a dict with everything the build needs."""
    tenants = {t["name"]: t for t in intent["tenant"]}
    underlay = ipaddress.ip_network(topo["underlay"]["network"])
    switches = [s["name"] for s in topo["underlay"]["switch"]]

    hvs = {}
    for hv in topo["hypervisor"]:
        last = int(ipaddress.ip_address(hv["underlay-ip"])) & 255
        hvs[hv["name"]] = {
            "ip": hv["underlay-ip"],                          # the VTEP IP
            "cidr": f"{hv['underlay-ip']}/{underlay.prefixlen}",
            "uplinks": list(hv["uplink"]),                    
            # static mode only: one small subnet per switch, 10.83.<k>.<last>
            # (k = 1 for the first switch, 2 for the second)
            "link_ip": {sw: str(underlay.network_address + 256 * (k + 1) + last)
                        for k, sw in enumerate(switches)},
        }

    eps = {}
    for ep in topo["endpoint"]:
        t = tenants[ep["tenant"]]
        vni = int(t["vni"])
        prefix = ipaddress.ip_network(t["subnet"]).prefixlen
        prefix6 = ipaddress.ip_network(t["ipv6-subnet"]).prefixlen 
        last = int(ipaddress.ip_address(ep["ip"])) & 255
        eps[ep["name"]] = {
            "tenant": ep["tenant"],
            "vni": vni,
            "hv": ep["hypervisor"],
            "ip": ep["ip"],
            "cidr": f"{ep['ip']}/{prefix}",
            "ipv6": ep["ipv6"],                   # the endpoint's IPv6 address
            "cidr6": f"{ep['ipv6']}/{prefix6}",               
            # MAC = 02:<VNI in 3 bytes>:00:<last IP byte>
            "mac": f"02:{(vni >> 16) & 255:02x}:{(vni >> 8) & 255:02x}:{vni & 255:02x}:00:{last:02x}",
        }
    return {
        "backup": backup,
        "switches": switches,
        "mtu": int(topo["underlay"].get("mtu", 9000)),  # c2-topology.yang default
        # curveball: how the two uplinks are used, and how fast each one is
        "bond_mode": topo["underlay"].get("bond-mode", "active-backup"),  # YANG default
        "uplink_mbps": topo["underlay"].get("uplink-mbps"),     # None = no limit
        "priority": [{"name": p["name"],
                      "vni": int(tenants[p["tenant"]]["vni"]),
                      "protocol": p.get("protocol", "udp"),
                      "port": int(p["port"])}
                     for p in topo["underlay"].get("priority-traffic", [])],
        "hvs": hvs,
        "eps": eps,
        "tenants": tenants,
    }


def uplink_port(hv, sw):
    """The hv's interface towards the underlay switch, exp: hv1-sw1."""
    return f"{hv}-{sw}"


def vtep_dev(hv, plan):
    """Which interface VXLAN sends out of: the bond, or (static) let routing decide."""
    return "bond0" if plan["backup"] == "bond" else None


def capture_port(hv, plan):
    """Where to watch the underlay traffic of one hv."""
    return "bond0" if plan["backup"] == "bond" else uplink_port(hv, plan["switches"][0])


def underlay_commands(plan, hv):
    """give one hv its underlay address and backup path."""
    h = plan["hvs"][hv]
    mtu = plan["mtu"]
    cmds = []
    if plan["backup"] == "bond":
        # Two uplinks -> one bond. miimon 100 = check each link every 100 ms.
        if plan["bond_mode"] == "balance-tlb":
            # both uplinks send; each flow is placed by a hash of its IPs and ports
            # (tlb_dynamic_lb 0 = use that hash). VXLAN gives every inner flow its
            # own outer source port, so different uploads land on different uplinks.
            cmds.append("ip link add bond0 type bond mode balance-tlb tlb_dynamic_lb 0 "
                        "xmit_hash_policy layer3+4 miimon 100")
        else:
            # active-backup: only one uplink is used; the other waits for a failure
            cmds.append("ip link add bond0 type bond mode active-backup miimon 100")
        for sw in h["uplinks"]:
            port = uplink_port(hv, sw)
            cmds.append(f"ip link set {port} down")           # must be down to join a bond
            cmds.append(f"ip link set {port} master bond0")
        if plan["bond_mode"] == "active-backup":
            # active-backup: prefer the first switch; go back to it when it recovers
            cmds.append(f"ip link set bond0 type bond primary {uplink_port(hv, h['uplinks'][0])}")
        # balance-tlb: no primary. With a primary, the bond moves back to sw1 after a repair
        # and many flows stop getting through (improved run: 91 Mbit/s after the cable came back;
        # C2/tests/demo_primary_bug.py: 27/64 flows answered). --failover now checks this.
        cmds.append(f"ip link set bond0 mtu {mtu}")
        cmds.append("ip link set bond0 up")
        cmds.append(f"ip addr add {h['cidr']} dev bond0")
    else:
        # Static. VTEP IP on 'lo', so it stays up whichever uplink works.
        cmds.append(f"ip addr add {h['ip']}/32 dev lo")
        # Ignore routes whose link is down, so the metric 20 backup takes over.
        cmds.append("sysctl -qw net.ipv4.conf.all.ignore_routes_with_linkdown=1")
        # Replies may come back on the other uplink; do not drop them.
        cmds.append("sysctl -qw net.ipv4.conf.all.rp_filter=0 net.ipv4.conf.default.rp_filter=0")
        for sw in h["uplinks"]:
            port = uplink_port(hv, sw)
            cmds.append(f"ip addr add {h['link_ip'][sw]}/24 dev {port}")
            cmds.append(f"ip link set {port} mtu {mtu} up")
        for other, o in plan["hvs"].items():
            if other == hv:
                continue
            for k, sw in enumerate(h["uplinks"]):
                metric = 10 * (k + 1)                         # sw1 = 10 (main), sw2 = 20 (backup)
                cmds.append(f"ip route add {o['ip']}/32 via {o['link_ip'][sw]} "
                            f"dev {uplink_port(hv, sw)} metric {metric}")
    for sw in h["uplinks"]:
        cmds += uplink_qos_commands(plan, uplink_port(hv, sw))
    return cmds


def uplink_qos_commands(plan, port):
    """Limit one uplink to uplink-mbps, and let priority traffic go first.
    No uplink-mbps -> no commands, so the uplink behaves as before."""
    rate = plan["uplink_mbps"]
    if not rate:
        return []
    fast = max(1, rate // 10)          # guaranteed share for priority traffic
    cmds = [
        # htb = a speed limit with classes; unmatched traffic goes to class 1:20
        f"tc qdisc add dev {port} root handle 1: htb default 20",
        f"tc class add dev {port} parent 1: classid 1:1 htb rate {rate}mbit ceil {rate}mbit quantum 1514",
        # 1:10 priority (prio 0 is served first), 1:20 everything else
        f"tc class add dev {port} parent 1:1 classid 1:10 htb rate {fast}mbit ceil {rate}mbit prio 0 quantum 1514",
        f"tc class add dev {port} parent 1:1 classid 1:20 htb rate {rate - fast}mbit ceil {rate}mbit prio 1 quantum 1514",
    ]
    for p in plan["priority"]:
        cmds += priority_filters(port, p)
    return cmds


def priority_filters(port, p):
    """tc filters that send one priority-traffic entry to class 1:10.
    On the uplink the traffic is inside VXLAN, so we look past the outer
    headers: outer IPv4 (20 bytes) + UDP (8) + VXLAN (8) + inner Ethernet (14)."""
    proto = 17 if p["protocol"] == "udp" else 6
    outer = ("match ip protocol 17 0xff "                   # outer header is UDP...
             "match u16 4789 0xffff at 22 "                  # ...to the VXLAN port
             f"match u32 {p['vni'] << 8:#010x} 0xffffff00 at 32 ")   # this tenant's VNI
    inner = {
        # inner IPv4: protocol at 59, ports at 70 (source) and 72 (destination)
        "4": (f"match u16 0x0800 0xffff at 48 match u8 {proto} 0xff at 59 ", 70),
        # inner IPv6: next header at 56, ports at 90 (source) and 92 (destination)
        "6": (f"match u16 0x86dd 0xffff at 48 match u8 {proto} 0xff at 56 ", 90),
    }
    cmds = []
    for kind, (head, sport_at) in inner.items():
        for at in (sport_at, sport_at + 2):       # the port as source or destination
            cmds.append(f"tc filter add dev {port} parent 1: protocol ip prio 1 u32 "
                        f"{outer}{head}match u16 {p['port']} 0xffff at {at} flowid 1:10")
    return cmds


def tenant_commands(plan, hv, tenant_name):
    """give one hypervisor one tenant."""
    vni = int(plan["tenants"][tenant_name]["vni"])
    br, vx = f"br{vni}", f"vxlan{vni}"
    local = plan["hvs"][hv]["ip"]
    dev = vtep_dev(hv, plan)
    cmds = []

    # a private bridge for this tenant on this hv
    cmds.append(f"ip link add {br} type bridge")
    cmds.append(f"ip link set {br} up")
    # the VTEP: VXLAN device with this tenant's VNI
    cmds.append(f"ip link add {vx} type vxlan id {vni} local {local} dstport 4789"
                + (f" dev {dev}" if dev else ""))
    cmds.append(f"ip link set {vx} master {br}")
    cmds.append(f"ip link set {vx} up")
    # this tenant's endpoints on this hv join the bridge
    for ep, e in plan["eps"].items():
        if e["hv"] == hv and e["tenant"] == tenant_name:
            cmds.append(f"ip link set {hv}-{ep} master {br}")
            cmds.append(f"ip link set {hv}-{ep} up")
    # head-end replication: flood unknown/broadcast frames to every other hv of this tenant
    others = sorted({e["hv"] for e in plan["eps"].values()
                     if e["tenant"] == tenant_name and e["hv"] != hv})
    for other in others:
        cmds.append(f"bridge fdb append 00:00:00:00:00:00 dev {vx} dst {plan['hvs'][other]['ip']}")
    return cmds


def run(node, cmds, title):
    """Print and run a list of commands on one node."""
    print(f"\n*** {title}")
    for c in cmds:
        print(f"  {c}")
        out = node.cmd(c).strip()
        if out:
            print(f"      {out}")


# 3. Build the network in Mininet
def build(plan):
    net = Mininet(controller=None, switch=LinuxBridge)   
    sws = {sw: net.addSwitch(sw) for sw in plan["switches"]}

    for hv in plan["hvs"]:
        net.addHost(hv, ip=None)
    for ep in plan["eps"]:
        net.addHost(ep, ip=None)

    # Underlay cables: every hv <-> each of its switches (hv1-sw1, hv1-sw2).
    for hv, h in plan["hvs"].items():
        for sw in h["uplinks"]:
            net.addLink(hv, sws[sw], intfName1=uplink_port(hv, sw))


    # bond mode: one cable between the switches, so hv1 on sw1 can still reach
    # hv2 after hv2 has moved to sw2. (No loop: a bond never forwards from one uplink to the other.)
    if plan["backup"] == "bond":
        first, second = plan["switches"][0], plan["switches"][1]
        net.addLink(sws[first], sws[second])

    # Endpoint cables: endpoint <-> its hv.
    for ep, e in plan["eps"].items():
        net.addLink(e["hv"], ep, intfName1=f"{e['hv']}-{ep}", intfName2=f"{ep}-eth0",
                    params2={"ip": e["cidr"]})

    net.start()

    for n in [*plan["hvs"], *plan["eps"]]:
        # Keep IPv6 off until the endpoint MACs and tenant bridges are ready.
        net.get(n).cmd("sysctl -qw net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1")

    # Underlay MTU (9000) on every switch port and every hv uplink
    for sw in sws.values():
        for intf in sw.intfList():
            if intf.name != "lo":
                sw.cmd(f"ip link set {intf.name} mtu {plan['mtu']}")
    for hv, h in plan["hvs"].items():
        for sw in h["uplinks"]:
            net.get(hv).cmd(f"ip link set {uplink_port(hv, sw)} mtu {plan['mtu']}")

    # Underlay addresses + backup path
    for hv in plan["hvs"]:
        run(net.get(hv), underlay_commands(plan, hv), f"Underlay ({plan['backup']}) on {hv}")

    # Endpoints: fixed MAC + tenant MTU
    for ep, e in plan["eps"].items():
        net.get(e["hv"]).cmd(f"ip link set {e['hv']}-{ep} mtu {TENANT_MTU}")
        net.get(ep).cmd(f"ip link set {ep}-eth0 down; "
                        f"ip link set {ep}-eth0 address {e['mac']} mtu {TENANT_MTU}; "
                        f"ip link set {ep}-eth0 up")

    # VTEPs: for every tenant it hosts
    for hv in plan["hvs"]:
        hosted = sorted({e["tenant"] for e in plan["eps"].values() if e["hv"] == hv})
        cmds = []
        for t in hosted:
            cmds += tenant_commands(plan, hv, t)
        run(net.get(hv), cmds, f"VTEP commands on {hv} ({plan['hvs'][hv]['ip']}), tenants: {', '.join(hosted)}")
        for t in hosted:
            vni = plan["tenants"][t]["vni"]
            net.get(hv).cmd(f"ip link set br{vni} type bridge mcast_snooping 0; ip link set br{vni} multicast off")
    enable_ipv6(net, plan)
    return net


# 4. Isolation tests
def ping_counts(output, status, expected):
    """A completed ping with zero replies is different from a failed command."""
    match = re.search(r"(\d+) packets transmitted, (\d+) received", output)
    if status not in (0, 1) or not match:
        raise RuntimeError(f"Ping failed (exit {status}): {output.strip() or 'no summary'}")
    sent, received = map(int, match.groups())
    if sent != expected or received > sent:
        raise RuntimeError(f"Invalid ping measurement: expected {expected}, sent {sent}, received {received}")
    return sent, received


def ping(net, src, dst_ip, count=3):
    """True if src gets at least one reply from dst_ip."""
    family = "-6" if ":" in dst_ip else "-4"
    out, err, status = net.get(src).pexec(
        ["env", "LC_ALL=C", "ping", family, "-c", str(count), "-W", "1", dst_ip])
    _, received = ping_counts(out + err, status, count)
    return received > 0


def frames_from(net, listeners, mac, action):
    """Run action() while tcpdump listens on each listener's interface.
    Returns {listener: number of frames seen whose SOURCE MAC is `mac`}.
    Filtering by MAC (not IP) matters: st1 and rs1 share an IP, not a MAC."""
    for ep in listeners:
        net.get(ep).cmd(f"tcpdump -i {ep}-eth0 -nn -l ether src {mac} > /tmp/c2_{ep}.txt 2>/dev/null &")
    time.sleep(1)                      # give tcpdump time to start
    try:
        action()
        time.sleep(1)
    finally:
        for ep in listeners:
            net.get(ep).cmd("kill %tcpdump 2>/dev/null")
    counts = {}
    for ep in listeners:
        out = net.get(ep).cmd(f"cat /tmp/c2_{ep}.txt").strip()
        counts[ep] = len(out.splitlines()) if out else 0
    return counts


def check(results, name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

def enable_ipv6(net, plan):
    """Turn IPv6 on for the endpoints only, and give each one its IPv6 address.
    Hypervisors and switches stay IPv4: VXLAN carries IPv6 frames over the IPv4 underlay."""
    for ep, e in plan["eps"].items():
        dev = f"{ep}-eth0"                                                 # the endpoint's only interface
        net.get(ep).cmd(f"sysctl -qw net.ipv6.conf.{dev}.accept_dad=0 "   # skip duplicate-address detection
                        f"net.ipv6.conf.{dev}.disable_ipv6=0")            # switch IPv6 back on for this interface
        net.get(ep).cmd(f"ip -6 addr add {e['cidr6']} dev {dev} nodad")   # add the IPv6 address, usable at once
    time.sleep(1)                                                          # let the link-local addresses come up

def run_tests(net, plan):
    eps = plan["eps"]
    results = []
    print(f"\n=== C2 isolation tests (backup: {plan['backup']}) ===")
    time.sleep(2)                      # let links settle before the first ping

    # T1-T3: same tenant, different hv -- using VXLAN -- can ping
    check(results, "T1 st1 -> st2 (startup, hv1 -> hv2) reachable", ping(net, "st1", eps["st2"]["ip"]))
    check(results, "T2 rs1 -> rs2 (research, hv1 -> hv2) reachable", ping(net, "rs1", eps["rs2"]["ip"]))
    check(results, "T3 cam1 -> cctv1 (building, hv1 -> hv3) reachable", ping(net, "cam1", eps["cctv1"]["ip"]))

    # T4: overlapping IPs. st2 and rs2 are BOTH 10.83.10.2. st1 pings it:
    # frames from st1's MAC must reach st2 and never reach rs2.
    net.get("st1").cmd("ip neigh flush dev st1-eth0")
    got = frames_from(net, ["st2", "rs2"], eps["st1"]["mac"],
                      lambda: ping(net, "st1", eps["st2"]["ip"], count=5))
    check(results, "T4 st1 -> 10.83.10.2 reaches st2 only, rs2 sees nothing from st1",
          got["st2"] > 0 and got["rs2"] == 0, f"st2 saw {got['st2']} frames, rs2 saw {got['rs2']}")

    # T5: st1 learned st2's MAC (VNI 100 = 0x64), never rs2's (VNI 200 = 0xc8)
    neigh = net.get("st1").cmd(f"ip neigh show {eps['st2']['ip']}").strip()
    check(results, "T5 st1's ARP entry for 10.83.10.2 is st2's MAC",
          eps["st2"]["mac"] in neigh and eps["rs2"]["mac"] not in neigh, neigh)

    # T6-T7: a tenant cannot reach building systems, even if it fakes a
    # building IP: the building is a different VNI, so there is no L2 path.
    for src in ("st1", "rs1"):
        net.get(src).cmd(f"ip addr add 10.83.99.250/24 dev {src}-eth0")
        try:
            reached = ping(net, src, eps["cam1"]["ip"]) or ping(net, src, eps["cctv1"]["ip"])
        finally:
            net.get(src).cmd(f"ip addr del 10.83.99.250/24 dev {src}-eth0")
        n = 6 if src == "st1" else 7
        check(results, f"T{n} {src} with a fake building IP cannot reach cam1/cctv1", not reached)

    # T8: rs1 sits on hv1 right next to st1
    # (same hv, same IP 10.83.10.1). rs1 pings 10.83.10.2: frames from rs1's
    # MAC must reach rs2, and never st1 (same hv) or st2 (same IP as rs2).
    net.get("rs1").cmd("ip neigh flush dev rs1-eth0")
    got = frames_from(net, ["rs2", "st1", "st2"], eps["rs1"]["mac"],
                      lambda: ping(net, "rs1", eps["rs2"]["ip"], count=5))
    check(results, "T8 rs1 -> 10.83.10.2 reaches rs2 only, st1 and st2 see nothing from rs1",
          got["rs2"] > 0 and got["st1"] == 0 and got["st2"] == 0,
          f"rs2 saw {got['rs2']}, st1 saw {got['st1']}, st2 saw {got['st2']}")

    # T9: show the underlay really carries VXLAN with the right VNI
    if net.get("hv1").cmd("which tcpdump").strip():
        hv1 = net.get("hv1")
        port = capture_port("hv1", plan)
        vni = eps["st1"]["vni"]
        # In VXLAN, UDP bytes 12-14 carry the VNI. The inner Ethernet type
        # at byte 28 must be IPv4 (0x0800), excluding IPv6 background traffic.
        capture_filter = (f"udp dst port 4789 and src host {plan['hvs']['hv1']['ip']} "
                          f"and dst host {plan['hvs']['hv2']['ip']} "
                          f"and (udp[12:4] >> 8) = {vni} and udp[28:2] = 0x0800")
        capture = hv1.popen(["tcpdump", "-i", port, "-nn", "-c", "1", capture_filter],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            time.sleep(1)
            ping(net, "st1", eps["st2"]["ip"], count=2)
            cap, _ = capture.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            raise RuntimeError("T9: no matching IPv4 VXLAN packet captured")
        finally:
            if capture.poll() is None:
                capture.kill()
                capture.communicate()
        print("    underlay capture on", port + ":")
        for line in cap.splitlines():
            print("      " + line)
        check(results, f"T9 underlay shows VXLAN (UDP 4789) with VNI {vni}",
              capture.returncode == 0 and f"vni {vni}" in cap.lower())
    else:
        print("[SKIP] T9 tcpdump not installed")

    # T10-T16: the same isolation tests over IPv6 (dual-stack overlay).
    check(results, "T10 st1 -> st2 over IPv6 (startup, hv1 -> hv2) reachable", ping(net, "st1", eps["st2"]["ipv6"]))
    check(results, "T11 rs1 -> rs2 over IPv6 (research, hv1 -> hv2) reachable", ping(net, "rs1", eps["rs2"]["ipv6"]))
    check(results, "T12 cam1 -> cctv1 over IPv6 (building, hv1 -> hv3) reachable", ping(net, "cam1", eps["cctv1"]["ipv6"]))

    # T13: overlapping IPv6. st2 and rs2 share the same IPv6; frames from st1 must reach st2 only.
    net.get("st1").cmd("ip -6 neigh flush dev st1-eth0")                  # forget old neighbours first
    got = frames_from(net, ["st2", "rs2"], eps["st1"]["mac"],
                      lambda: ping(net, "st1", eps["st2"]["ipv6"], count=5))
    check(results, f"T13 st1 -> {eps['st2']['ipv6']} reaches st2 only, rs2 sees nothing from st1",
          got["st2"] > 0 and got["rs2"] == 0, f"st2 saw {got['st2']} frames, rs2 saw {got['rs2']}")

    # T14: IPv6 has no ARP; neighbour discovery (NDP) must have learned st2's MAC, never rs2's.
    neigh = net.get("st1").cmd(f"ip -6 neigh show {eps['st2']['ipv6']}").strip()
    check(results, f"T14 st1's NDP entry for {eps['st2']['ipv6']} is st2's MAC",
          eps["st2"]["mac"] in neigh and eps["rs2"]["mac"] not in neigh, neigh)

    # T15-T16: a tenant with a fake building IPv6 still cannot reach the building (different VNI).
    for src, n in (("st1", 15), ("rs1", 16)):
        net.get(src).cmd(f"ip -6 addr add fd00:4883:99::250/64 dev {src}-eth0 nodad")   # pretend to be in the building subnet
        try:
            reached = ping(net, src, eps["cam1"]["ipv6"]) or ping(net, src, eps["cctv1"]["ipv6"])
        finally:
            net.get(src).cmd(f"ip -6 addr del fd00:4883:99::250/64 dev {src}-eth0")
        check(results, f"T{n} {src} with a fake building IPv6 cannot reach cam1/cctv1", not reached)

    passed = sum(results)
    print(f"\n=== Summary: {passed} passed, {len(results) - passed} failed ===")
    return all(results)


# 5. Failover tests: cut one underlay cable while st1 keeps pinging st2
def active_uplink(net, hv, plan):
    """Which uplink hv is using right now (for the printout)."""
    if plan["backup"] == "bond":
        out = net.get(hv).cmd("cat /proc/net/bonding/bond0")
        m = re.search(r"Currently Active Slave: (\S+)", out)
        return m.group(1) if m else "?"
    other = plan["hvs"]["hv2" if hv != "hv2" else "hv1"]["ip"]
    out = net.get(hv).cmd(f"ip route get {other}")
    m = re.search(r"dev (\S+)", out)
    return m.group(1) if m else "?"


def set_cable(net, hv, sw, state):
    """Simulate pulling (state='down') or plugging back (state='up') the
    hv <-> sw cable. Only the SWITCH end is switched off, like a dead switch
    port: the hv just sees 'no carrier', exactly as with a real cable pull,
    and keeps its own settings (addresses, routes, bond membership)."""
    link = net.linksBetween(net.get(hv), net.get(sw))[0]
    sw_end = link.intf1 if link.intf1.node.name == sw else link.intf2
    _, err, status = sw_end.node.pexec(["ip", "link", "set", sw_end.name, state])
    if status != 0:
        raise RuntimeError(f"Could not set {sw_end.name} {state}: {err.strip()}")


def tx_packets(node, ports):
    """How many packets each port has sent so far, read inside the node."""
    sent = {}
    for line in node.cmd("cat /proc/net/dev").splitlines():   # one line per interface
        if ":" in line:
            name, data = line.split(":", 1)
            sent[name.strip()] = int(data.split()[9])         # the 10th number is packets sent
    return [sent[p] for p in ports]


def load_shared(net, plan, hv, flows=64):
    """After a repair, check that both uplinks of hv still carry WORKING flows.
    The start-up endpoint on hv sends 64 small UDP flows (one source port each) to
    an echo on the other start-up endpoint, and counts which flows get an answer.
    balance-tlb spreads the flows over both uplinks, so if one uplink's flows are
    lost, about half the flows go unanswered. Sent packets alone are not enough:
    a flow can be sent and still never arrive."""
    src = "st1" if plan["eps"]["st1"]["hv"] == hv else "st2"         # the endpoint on this hv
    dst = "st2" if src == "st1" else "st1"                            # the endpoint on the other hv
    dst_ip = plan["eps"][dst]["ip"]
    node = net.get(hv)
    ports = [uplink_port(hv, sw) for sw in plan["hvs"][hv]["uplinks"]]
    echo = ("import socket, time\n"                                   # a small UDP echo, runs 60 s at most
            "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "s.bind(('', 9009))\n"
            "s.settimeout(0.5)\n"
            "end = time.time() + 60\n"
            "while time.time() < end:\n"
            "    try:\n"
            "        data, addr = s.recvfrom(2048)\n"
            "        s.sendto(data, addr)\n"                         # send every packet straight back
            "    except socket.timeout:\n"
            "        pass\n")
    sender = ("import socket\n"
              "answered = 0\n"
              f"for port in range(40000, {40000 + flows}):\n"             # one source port = one flow
              "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
              "    s.bind(('', port))\n"
              "    s.settimeout(0.3)\n"
              f"    for _ in range(5): s.sendto(b'x' * 200, ('{dst_ip}', 9009))\n"   # 5 packets per flow
              "    try:\n"
              "        s.recvfrom(2048)\n"                               # at least one answer came back
              "        answered += 1\n"
              "    except socket.timeout:\n"
              "        pass\n"
              "    s.close()\n"
              "print(answered)\n")
    server = net.get(dst).popen(["python3", "-c", echo])             # start the echo on the far endpoint
    try:
        time.sleep(0.5)                                               # give the echo time to start
        before = tx_packets(node, ports)
        out, err, status = net.get(src).pexec(["python3", "-c", sender])
        if status != 0:
            raise RuntimeError(f"Could not send the test flows from {src}: {err.strip()}")
        time.sleep(0.5)                                               # let the last packets leave
        sent = [a - b for a, b in zip(tx_packets(node, ports), before)]
    finally:
        server.kill()                                                 # stop the echo
        server.wait()
    answered = int(out.split()[-1])
    total = sum(sent)
    spread = total > 0 and all(n >= 0.2 * total for n in sent)        # every uplink sends at least 20%
    ok = spread and answered >= 0.9 * flows                           # and almost every flow works
    detail = (", ".join(f"{p} sent {n}" for p, n in zip(ports, sent))
              + f" of {total} packets, {answered}/{flows} flows answered")
    return ok, detail

def failover_case(net, plan, hv, sw, label):
    """st1 pings st2 every 0.1 s for 8 s; the hv<->sw cable is cut after 2 s.
    Returns a dict with what happened."""
    st1, dst = net.get("st1"), plan["eps"]["st2"]["ip"]
    print(f"\n--- {label}: cut {hv} <-> {sw} while st1 pings st2 every 0.1 s ---")
    print(f"    before: hv1 uses {active_uplink(net, 'hv1', plan)}, hv2 uses {active_uplink(net, 'hv2', plan)}")

    probe = st1.popen(["env", "LC_ALL=C", "ping", "-i", "0.1", "-c", "80", "-W", "1", dst],
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(2)
        set_cable(net, hv, sw, "down")
        print(f"    cable {hv} <-> {sw} is DOWN")
        out, _ = probe.communicate(timeout=15)
        sent, got = ping_counts(out, probe.returncode, 80)
        lost = sent - got

        print(f"    after:  hv1 uses {active_uplink(net, 'hv1', plan)}, hv2 uses {active_uplink(net, 'hv2', plan)}")
        still_ok = ping(net, "st1", dst, count=3)
        print(f"    {sent} sent, {got} received, {lost} lost")
        print(f"    st1 -> st2 with the cable still down: {'WORKS' if still_ok else 'BROKEN'}")
    finally:
        set_cable(net, hv, sw, "up")
        if probe.poll() is None:
            probe.kill()
            probe.communicate()
    time.sleep(3)
    back = ping(net, "st1", dst, count=3)
    print(f"    cable back up, st1 -> st2: {'WORKS' if back else 'BROKEN'}")
    shared = None                                                     # only checked for balance-tlb
    if plan["backup"] == "bond" and plan.get("bond_mode") == "balance-tlb":
        shared = load_shared(net, plan, hv)                           # both uplinks must send again
        print(f"    after repair, {hv} {shared[1]}")
    return {"case": label, "sent": sent, "lost": lost, "survived": still_ok, "back": back,
            "shared": shared}


def run_failover(net, plan):
    print(f"\n=== C2 failover tests (backup: {plan['backup']}) ===")
    time.sleep(2)
    ping(net, "st1", plan["eps"]["st2"]["ip"], count=3)  # warm up ARP / VTEP tables
    first = plan["switches"][0]
    results = [
        failover_case(net, plan, "hv1", first, "F1 local cable"),    # st1's own hv loses sw1
        failover_case(net, plan, "hv2", first, "F2 remote cable"),   # the other end loses sw1
    ]
    print(f"\n=== Failover summary (backup: {plan['backup']}) ===")
    for r in results:
        print(f"{r['case']}: lost {r['lost']}/{r['sent']} pings (100 ms interval), "
              f"survives cable cut: {'YES' if r['survived'] else 'NO'}, "
              f"after repair: {'OK' if r['back'] else 'BROKEN'}")
    for r in results:
        if r["shared"] is not None:                                   # balance-tlb only
            ok, detail = r["shared"]
            print(f"Load sharing after the {r['case']} repair: {'OK' if ok else 'FLOWS LOST'}, {detail}")
    return all(r["survived"] and r["back"] and (r["shared"] is None or r["shared"][0])
               for r in results)


def arg_value(flag, default=None):
    """Value after a command-line flag, e.g. --backup static -> 'static'."""
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else default


if __name__ == "__main__":
    test_mode = "--test" in sys.argv[1:]
    failover_mode = "--failover" in sys.argv[1:]
    script = arg_value("--script")
    topology_file = arg_value("--topology", TOPOLOGY_FILE)
    backup = arg_value("--backup", "bond")
    if backup not in BACKUP_MODES:
        sys.exit(f"--backup must be one of {BACKUP_MODES}")

    gate(topology_file)                                              # 1. validate first
    plan = make_plan(load_yaml(INTENT_FILE), load_yaml(topology_file), backup)   # 2. plan
    setLogLevel("output")
    net = build(plan)                                                # 3. build

    print(f"\nBackup mechanism: {backup}")
    print("Hypervisors: " + ", ".join(f"{hv} {h['ip']}" for hv, h in plan["hvs"].items()))
    for t in plan["tenants"]:
        members = [f"{ep} {e['ip']} {e['ipv6']} on {e['hv']}" for ep, e in plan["eps"].items() if e["tenant"] == t]   # show both addresses
        print(f"Tenant {t} (VNI {plan['tenants'][t]['vni']}): " + ", ".join(members))

    try:
        if test_mode:
            ok = run_tests(net, plan)                # 4. isolation tests
        elif failover_mode:
            ok = run_failover(net, plan)             # 5. failover tests
        elif script:
            CLI(net, script=script)                  # scripted demo
            ok = True
        else:
            CLI(net)
            ok = True
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(2)
    finally:
        net.stop()                                   # always clean up
    sys.exit(0 if ok else 1)