"""
C2: build the Teras Hub network in Mininet from C1/teras.yaml + C2/topology.yaml.
- underlay: ONE switch; the second switch and the backup path 
  are added in a later stage
- every hypervisor is a VTEP: per tenant, a Linux bridge + a VXLAN device
- every endpoint is a Mininet host plugged into its hypervisor
"""

import ipaddress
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


# 1. Gate: validate before building anything
def gate():
    """Run C2/validate.py, which runs C1's check first. Stop if it fails."""
    result = subprocess.run([sys.executable, "C2/validate.py", topology_file])
    if result.returncode != 0:
        sys.exit("Validation failed: nothing was built.")


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# 2. Plan: work out every name, IP, VNI and MAC from the two files
def make_plan(intent, topo):
    """Return a dict with everything the build needs."""
    tenants = {t["name"]: t for t in intent["tenant"]}
    underlay = ipaddress.ip_network(topo["underlay"]["network"])

    hvs = {}
    for hv in topo["hypervisor"]:
        hvs[hv["name"]] = {
            "ip": hv["underlay-ip"],
            "cidr": f"{hv['underlay-ip']}/{underlay.prefixlen}",
        }

    eps = {}
    for ep in topo["endpoint"]:
        t = tenants[ep["tenant"]]
        vni = int(t["vni"])
        prefix = ipaddress.ip_network(t["subnet"]).prefixlen
        last = int(ipaddress.ip_address(ep["ip"])) & 255
        eps[ep["name"]] = {
            "tenant": ep["tenant"],
            "vni": vni,
            "hv": ep["hypervisor"],
            "ip": ep["ip"],
            "cidr": f"{ep['ip']}/{prefix}",
            # MAC = 02:<VNI in 3 bytes>:00:<last IP byte>
            "mac": f"02:{(vni >> 16) & 255:02x}:{(vni >> 8) & 255:02x}:{vni & 255:02x}:00:{last:02x}",
        }
    return {
        "switch": topo["underlay"]["switch"][0]["name"],   # stage 1: first switch only
        "mtu": int(topo["underlay"]["mtu"]),
        "hvs": hvs,
        "eps": eps,
        "tenants": tenants,
    }


def uplink_port(hv, plan):
    """The hv's interface towards the underlay switch, exp: hv1-sw1."""
    return f"{hv}-{plan['switch']}"


def tenant_commands(plan, hv, tenant_name):
    """give one hypervisor one tenant."""
    vni = int(plan["tenants"][tenant_name]["vni"])
    br, vx = f"br{vni}", f"vxlan{vni}"
    local = plan["hvs"][hv]["ip"]
    cmds = []

    # a private bridge for this tenant on this hv
    cmds.append(f"ip link add {br} type bridge")
    cmds.append(f"ip link set {br} up")
    # the VTEP: VXLAN device with this tenant's VNI, sent out of the uplink
    cmds.append(f"ip link add {vx} type vxlan id {vni} local {local} dstport 4789 dev {uplink_port(hv, plan)}")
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


# 3. Build the network in Mininet
def build(plan):
    net = Mininet(controller=None, switch=LinuxBridge)   
    sw = net.addSwitch(plan["switch"])

    for hv in plan["hvs"]:
        net.addHost(hv, ip=None)
    for ep in plan["eps"]:
        net.addHost(ep, ip=None)

    # Underlay cables: hv <-> switch.
    for hv, h in plan["hvs"].items():
        net.addLink(hv, sw, intfName1=uplink_port(hv, plan), params1={"ip": h["cidr"]})

    # Endpoint cables: endpoint <-> its hv.
    for ep, e in plan["eps"].items():
        net.addLink(e["hv"], ep, intfName1=f"{e['hv']}-{ep}", intfName2=f"{ep}-eth0",
                    params2={"ip": e["cidr"]})

    net.start()

    nodes = [*plan["hvs"], *plan["eps"]]
    for n in nodes:
        # IPv4 only, so captures show only our traffic
        net.get(n).cmd("sysctl -qw net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1")

    # Underlay MTU (9000) on every underlay port, both ends
    for hv in plan["hvs"]:
        net.get(hv).cmd(f"ip link set {uplink_port(hv, plan)} mtu {plan['mtu']}")
    for intf in sw.intfList():
        if intf.name != "lo":
            sw.cmd(f"ip link set {intf.name} mtu {plan['mtu']}")

    # Endpoints: fixed MAC + tenant MTU
    for ep, e in plan["eps"].items():
        net.get(e["hv"]).cmd(f"ip link set {e['hv']}-{ep} mtu {TENANT_MTU}")
        net.get(ep).cmd(f"ip link set {ep}-eth0 down; "
                        f"ip link set {ep}-eth0 address {e['mac']} mtu {TENANT_MTU}; "
                        f"ip link set {ep}-eth0 up")

    for hv in plan["hvs"]:
        hosted = sorted({e["tenant"] for e in plan["eps"].values() if e["hv"] == hv})
        print(f"\n*** VTEP commands on {hv} ({plan['hvs'][hv]['ip']}), tenants: {', '.join(hosted)}")
        for t in hosted:
            for c in tenant_commands(plan, hv, t):
                print(f"  {c}")
                out = net.get(hv).cmd(c).strip()
                if out:
                    print(f"      {out}")
            vni = plan["tenants"][t]["vni"]
            net.get(hv).cmd(f"ip link set br{vni} type bridge mcast_snooping 0; ip link set br{vni} multicast off")
    return net


# 4. Isolation tests
def ping(net, src, dst_ip, count=3):
    """True if src gets at least one reply from dst_ip."""
    out = net.get(src).cmd(f"ping -c {count} -W 1 {dst_ip}")
    return " 0% packet loss" in out or (" 100% packet loss" not in out and "received" in out)


def frames_from(net, listeners, mac, action):
    """Run action() while tcpdump listens on each listener's interface.
    Returns {listener: number of frames seen whose SOURCE MAC is `mac`}.
    Filtering by MAC (not IP) matters: st1 and rs1 share an IP, not a MAC."""
    for ep in listeners:
        net.get(ep).cmd(f"tcpdump -i {ep}-eth0 -nn -l ether src {mac} > /tmp/c2_{ep}.txt 2>/dev/null &")
    time.sleep(1)                      # give tcpdump time to start
    action()
    time.sleep(1)
    counts = {}
    for ep in listeners:
        net.get(ep).cmd("kill %tcpdump 2>/dev/null")
        out = net.get(ep).cmd(f"cat /tmp/c2_{ep}.txt").strip()
        counts[ep] = len(out.splitlines()) if out else 0
    return counts


def check(results, name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def run_tests(net, plan):
    eps = plan["eps"]
    results = []
    print("\n=== C2 isolation tests ===")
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
        reached = ping(net, src, eps["cam1"]["ip"]) or ping(net, src, eps["cctv1"]["ip"])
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
        port = uplink_port("hv1", plan)
        hv1.cmd(f"tcpdump -i {port} -nn -c 4 udp port 4789 > /tmp/c2_vxlan.txt 2>&1 &")
        time.sleep(1)
        ping(net, "st1", eps["st2"]["ip"], count=2)
        time.sleep(1)
        hv1.cmd("kill %tcpdump 2>/dev/null; pkill -f 'tcpdump -i hv1' 2>/dev/null")
        cap = hv1.cmd("cat /tmp/c2_vxlan.txt").strip()
        print("    underlay capture on", port + ":")
        for line in cap.splitlines():
            print("      " + line)
        check(results, "T9 underlay shows VXLAN (UDP 4789) with VNI 100", "vni 100" in cap.lower())
    else:
        print("[SKIP] T9 tcpdump not installed")

    passed = sum(results)
    print(f"\n=== Summary: {passed} passed, {len(results) - passed} failed ===")
    return all(results)


if __name__ == "__main__":
    test_mode = "--test" in sys.argv[1:]

    script = sys.argv[sys.argv.index("--script") + 1] if "--script" in sys.argv else None
    # --topology FILE: build from another topology file instead of C2/topology.yaml
    topology_file = sys.argv[sys.argv.index("--topology") + 1] if "--topology" in sys.argv else TOPOLOGY_FILE

    gate()                                           # 1. validate first
    plan = make_plan(load_yaml(INTENT_FILE), load_yaml(topology_file))   # 2. plan
    setLogLevel("output")
    net = build(plan)                                # 3. build

    print("\nHypervisors: " + ", ".join(f"{hv} {h['ip']}" for hv, h in plan["hvs"].items()))
    for t in plan["tenants"]:
        members = [f"{ep} {e['ip']} on {e['hv']}" for ep, e in plan["eps"].items() if e["tenant"] == t]
        print(f"Tenant {t} (VNI {plan['tenants'][t]['vni']}): " + ", ".join(members))

    try:
        if test_mode:
            ok = run_tests(net, plan)                # 4. test
        elif script:
            CLI(net, script=script)                  # scripted demo
            ok = True
        else:
            CLI(net)
            ok = True
    finally:
        net.stop()                                   # always clean up
    sys.exit(0 if ok else 1)
