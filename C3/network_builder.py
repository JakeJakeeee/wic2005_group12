"""
C3 Network Builder: reuses C2's underlay, VXLAN, and IPv6 setup,
and adds C3's policy loading, OVS OpenFlow 1.3 bridges, and cleanup.
"""

from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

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
underlay_commands = c2_net.underlay_commands

# All six policies from C1/teras.yaml.
SELECTED_POLICIES = {
    "allow-startup-https",
    "allow-startup-video-call",
    "allow-research-ssh",
    "allow-building-sensors",
    "deny-startup-to-building",
    "deny-research-to-building",
}


def checked(node, command):
    """Run one command inside the node. Keep warnings separate from exit status."""
    out, err, status = node.pexec(shlex.split(command))
    if status:
        raise RuntimeError(
            f"{node.name} failed (exit {status}): {command}\n{err.strip() or out.strip()}"
        )
    return out.strip()


def run(node, commands, title):
    print(f"\n*** {title}")
    for command in commands:
        print(f"  {command}")
        checked(node, command)


def udp_reply_pairs(plan, tenant_name, address):
    """Limit UDP replies to distinct configured endpoints in this tenant."""
    hosts = [ep[address] for ep in plan["eps"].values() if ep["tenant"] == tenant_name]
    return [(src, dst) for src in hosts for dst in hosts if src != dst]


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
        (
            f"ovsdb-tool create {directory}/conf.db "
            "/usr/share/openvswitch/vswitch.ovsschema"
        ),
        (
            f"ovsdb-server --remote=punix:{directory}/db.sock "
            f"--pidfile={directory}/ovsdb.pid --unixctl={directory}/db.ctl --detach "
            f"{directory}/conf.db"
        ),
        (
            f"ovs-vswitchd unix:{directory}/db.sock "
            f"--pidfile={directory}/vswitchd.pid --unixctl={directory}/switch.ctl --detach"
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

    try:
        _configure(net, plan)
        return net
    except BaseException:
        # A failed build never returns the network to the caller.
        try:
            cleanup_ovs(plan)
        finally:
            net.stop()
        raise


def _configure(net, plan):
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
        checked(
            net.get(name),
            "sysctl -qw "
            "net.ipv6.conf.all.disable_ipv6=1 "
            "net.ipv6.conf.default.disable_ipv6=1"
        )

    # Set underlay MTU (9000) on switches and hypervisor uplinks.
    for switch in switches.values():
        for intf in switch.intfList():
            if intf.name != "lo":
                checked(switch, f"ip link set {intf.name} mtu {plan['mtu']}")

    for hv, hypervisor in plan["hvs"].items():
        for sw in hypervisor["uplinks"]:
            checked(net.get(hv), f"ip link set {uplink_port(hv, sw)} mtu {plan['mtu']}")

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

        checked(net.get(hv), f"ip link set {hv_port} mtu {TENANT_MTU}")
        checked(net.get(hv), f"ethtool -K {hv_port} tx off rx off")
        checked(net.get(ep), f"ethtool -K {ep_port} tx off rx off")
        checked(net.get(ep), f"ip link set {ep_port} down")
        checked(net.get(ep), f"ip link set {ep_port} address {endpoint['mac']} mtu {TENANT_MTU}")
        checked(net.get(ep), f"ip link set {ep_port} up")

    # Create tenant bridges and VXLAN tunnels on each hypervisor.
    for hv in plan["hvs"]:
        if plan["acl"] == "openflow":
            # Never remove a directory belonging to a different run.
            directory = Path(f"/tmp/ovs_{hv}")
            directory.mkdir(mode=0o700)
            plan.setdefault("_ovs_dirs", []).append(str(directory))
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
                checked(net.get(hv), f"ip link set br{vni} type bridge mcast_snooping 0")
                checked(net.get(hv), f"ip link set br{vni} multicast off")

    c2_net.enable_ipv6(net, plan)
    # C2's helper uses cmd(), so check the resulting addresses explicitly.
    for ep, endpoint in plan["eps"].items():
        addresses = checked(net.get(ep), f"ip -o addr show dev {ep}-eth0").split()
        for key in ("cidr", "cidr6"):
            if endpoint[key] not in addresses:
                raise RuntimeError(f"{ep} missing {endpoint[key]}")


def cleanup_ovs(plan):
    """Stop only our own OVS daemons, including after partial startup."""
    errors = []
    for path in plan.pop("_ovs_dirs", []):
        directory = Path(path)
        for name, control in (("vswitchd", "switch"), ("ovsdb", "db")):
            pid = directory / f"{name}.pid"
            if not pid.exists():
                continue
            try:
                subprocess.run(
                    ["ovs-appctl", "-t", str(directory / f"{control}.ctl"), "exit"],
                    check=True, timeout=5, capture_output=True,
                )
                for _ in range(50):
                    if not pid.exists():
                        break
                    time.sleep(0.05)
                if pid.exists():
                    errors.append(f"{name} did not stop in {directory}")
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(str(exc))
        if not list(directory.glob("*.pid")):
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                errors.append(str(exc))
    if errors:
        raise RuntimeError("OVS cleanup failed: " + ", ".join(errors))
