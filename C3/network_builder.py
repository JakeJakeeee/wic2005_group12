"""
C3 Network Builder: reuses C2's underlay, VXLAN, and IPv6 setup,
and adds C3's policy loading, OVS OpenFlow 1.3 bridges, and cleanup.
"""

from pathlib import Path
import subprocess
import sys

from mininet.net import Mininet
from mininet.nodelib import LinuxBridge

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from C2 import build_network as c2_net


# Re-export C2 constants and helpers so C3/build_network.py stays clean.
INTENT_FILE = c2_net.INTENT_FILE
TOPOLOGY_FILE = c2_net.TOPOLOGY_FILE
TENANT_MTU = c2_net.TENANT_MTU
BACKUP_MODES = c2_net.BACKUP_MODES
ACL_MODES = ("none", "static", "openflow")

load_yaml = c2_net.load_yaml
uplink_port = c2_net.uplink_port
vtep_dev = c2_net.vtep_dev
run = c2_net.run
underlay_commands = c2_net.underlay_commands

# All five policies from C1/teras.yaml.
SELECTED_POLICIES = {
    "allow-startup-https",
    "allow-research-ssh",
    "allow-building-sensors",
    "deny-startup-to-building",
    "deny-research-to-building",
}


def make_plan(intent, topo, backup, acl_mode):
    """Extend C2's dual-stack network plan with C3's ACL mode and C1 policies."""
    plan = c2_net.make_plan(intent, topo, backup)

    if backup == "bond" and len(plan["switches"]) < 2:
        raise ValueError("Bond mode requires at least two underlay switches.")

    policies = [
        p for p in intent.get("policy", [])
        if p["name"] in SELECTED_POLICIES
    ]

    missing = SELECTED_POLICIES - {p["name"] for p in policies}
    if missing:
        raise ValueError(
            "Missing required C1 policies: " + ", ".join(sorted(missing))
        )

    plan["acl"] = acl_mode
    plan["policies"] = policies
    return plan


def start_hv_ovs(node, hv):
    """Start a private OVS instance for one hypervisor (OpenFlow mode only)."""
    directory = f"/tmp/ovs_{hv}"

    commands = [
        f"rm -rf {directory} && mkdir -p {directory}",
        (
            f"ovsdb-tool create {directory}/conf.db "
            "/usr/share/openvswitch/vswitch.ovsschema"
        ),
        (
            f"ovsdb-server --remote=punix:{directory}/db.sock "
            f"--pidfile={directory}/ovsdb.pid --detach "
            f"{directory}/conf.db"
        ),
        (
            f"ovs-vswitchd unix:{directory}/db.sock "
            f"--pidfile={directory}/vswitchd.pid --detach"
        ),
    ]

    run(node, commands, f"Start isolated Open vSwitch on {hv}")


def tenant_commands(plan, hv, tenant_name):
    """Create one tenant's VXLAN + bridge (Linux bridge from C2, or OVS for OpenFlow)."""
    if plan["acl"] != "openflow":
        return c2_net.tenant_commands(plan, hv, tenant_name)

    vni = int(plan["tenants"][tenant_name]["vni"])
    vxlan = f"vxlan{vni}"
    local_ip = plan["hvs"][hv]["ip"]
    device = vtep_dev(hv, plan)
    db = f"--db=unix:/tmp/ovs_{hv}/db.sock"
    ovs_bridge = f"{hv}-br{vni}"

    commands = [
        (
            f"ovs-vsctl {db} --may-exist add-br {ovs_bridge} "
            f"-- set bridge {ovs_bridge} "
            "datapath_type=netdev protocols=OpenFlow13"
        ),
        f"ip link set {ovs_bridge} up",
        (
            f"ip link add {vxlan} type vxlan id {vni} "
            f"local {local_ip} dstport 4789"
            + (f" dev {device}" if device else "")
        ),
        f"ip link set {vxlan} up",
        f"ovs-vsctl {db} --may-exist add-port {ovs_bridge} {vxlan}",
    ]

    for ep, endpoint in plan["eps"].items():
        if endpoint["hv"] == hv and endpoint["tenant"] == tenant_name:
            port = f"{hv}-{ep}"
            commands.append(f"ip link set {port} up")
            commands.append(
                f"ovs-vsctl {db} --may-exist add-port {ovs_bridge} {port}"
            )

    # Head-end replication to every other hypervisor hosting this tenant.
    remote_hvs = sorted({
        endpoint["hv"]
        for endpoint in plan["eps"].values()
        if endpoint["tenant"] == tenant_name and endpoint["hv"] != hv
    })
    for remote_hv in remote_hvs:
        commands.append(
            f"bridge fdb append 00:00:00:00:00:00 "
            f"dev {vxlan} dst {plan['hvs'][remote_hv]['ip']}"
        )

    return commands


def build(plan):
    """Build the Mininet network, VXLAN overlay, and dual-stack endpoints."""
    net = Mininet(controller=None, switch=LinuxBridge)

    switches = {name: net.addSwitch(name) for name in plan["switches"]}

    for hv in plan["hvs"]:
        net.addHost(hv, ip=None)
    for ep in plan["eps"]:
        net.addHost(ep, ip=None)

    # Connect hypervisors to underlay switches.
    for hv, hypervisor in plan["hvs"].items():
        for sw in hypervisor["uplinks"]:
            net.addLink(hv, switches[sw], intfName1=uplink_port(hv, sw))

    # Link underlay switches in bond mode.
    if plan["backup"] == "bond":
        first, second = plan["switches"][:2]
        net.addLink(switches[first], switches[second])

    # Connect tenant endpoints to their hypervisors.
    for ep, endpoint in plan["eps"].items():
        net.addLink(
            endpoint["hv"],
            ep,
            intfName1=f"{endpoint['hv']}-{ep}",
            intfName2=f"{ep}-eth0",
            params2={"ip": endpoint["cidr"]},
        )

    net.start()

    # Keep IPv6 off until fixed MACs and tenant bridges are configured (matches C2).
    for name in [*plan["hvs"], *plan["eps"]]:
        net.get(name).cmd(
            "sysctl -qw "
            "net.ipv6.conf.all.disable_ipv6=1 "
            "net.ipv6.conf.default.disable_ipv6=1"
        )

    # Set underlay MTU (9000) on switches and hypervisor uplinks.
    for switch in switches.values():
        for intf in switch.intfList():
            if intf.name != "lo":
                switch.cmd(f"ip link set {intf.name} mtu {plan['mtu']}")

    for hv, hypervisor in plan["hvs"].items():
        for sw in hypervisor["uplinks"]:
            net.get(hv).cmd(
                f"ip link set {uplink_port(hv, sw)} mtu {plan['mtu']}"
            )

    # Configure underlay on each hypervisor (reusing C2).
    for hv in plan["hvs"]:
        run(
            net.get(hv),
            underlay_commands(plan, hv),
            f"Underlay ({plan['backup']}) on {hv}",
        )

    # Configure endpoint MACs, tenant MTU, and disable checksum offload for TCP/UDP ACL tests.
    for ep, endpoint in plan["eps"].items():
        hv = endpoint["hv"]
        hv_port = f"{hv}-{ep}"
        ep_port = f"{ep}-eth0"

        net.get(hv).cmd(
            f"ip link set {hv_port} mtu {TENANT_MTU}; "
            f"ethtool -K {hv_port} tx off rx off 2>/dev/null || true"
        )
        net.get(ep).cmd(
            f"ethtool -K {ep_port} tx off rx off 2>/dev/null || true"
        )
        net.get(ep).cmd(
            f"ip link set {ep_port} down; "
            f"ip link set {ep_port} address {endpoint['mac']} mtu {TENANT_MTU}; "
            f"ip link set {ep_port} up"
        )

    # Create tenant bridges and VXLAN tunnels on each hypervisor.
    for hv in plan["hvs"]:
        if plan["acl"] == "openflow":
            start_hv_ovs(net.get(hv), hv)

        hosted_tenants = sorted({
            endpoint["tenant"]
            for endpoint in plan["eps"].values()
            if endpoint["hv"] == hv
        })

        commands = []
        for tenant_name in hosted_tenants:
            commands.extend(tenant_commands(plan, hv, tenant_name))

        run(
            net.get(hv),
            commands,
            (
                f"VTEP commands on {hv} ({plan['hvs'][hv]['ip']}), "
                f"tenants: {', '.join(hosted_tenants)}"
            ),
        )

        if plan["acl"] != "openflow":
            for tenant_name in hosted_tenants:
                vni = plan["tenants"][tenant_name]["vni"]
                net.get(hv).cmd(
                    f"ip link set br{vni} type bridge mcast_snooping 0; "
                    f"ip link set br{vni} multicast off"
                )

    # Enable IPv6 on endpoints only, reusing C2's exact helper.
    c2_net.enable_ipv6(net, plan)
    return net


def cleanup_ovs(plan):
    """Stop the private OVS processes created for OpenFlow mode."""
    if plan["acl"] != "openflow":
        return

    for hv in plan["hvs"]:
        directory = f"/tmp/ovs_{hv}"
        subprocess.run(
            (
                f"kill $(cat {directory}/vswitchd.pid "
                f"{directory}/ovsdb.pid) 2>/dev/null || true"
            ),
            shell=True,
        )
        subprocess.run(["rm", "-rf", directory], check=False)

    subprocess.run(
        "rm -f /var/run/openvswitch/hv*.mgmt "
        "/var/run/openvswitch/hv*.snoop",
        shell=True,
        check=False,
    )
