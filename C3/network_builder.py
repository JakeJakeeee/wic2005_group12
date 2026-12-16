
import ipaddress
import subprocess

from mininet.net import Mininet
from mininet.nodelib import LinuxBridge


INTENT_FILE = "C1/teras.yaml"
TOPOLOGY_FILE = "C3/topology.yaml"

TENANT_MTU = 1500
BACKUP_MODES = ("bond", "static")
ACL_MODES = ("none", "static", "openflow")

# All five policies from C1/teras.yaml.
SELECTED_POLICIES = {
    "allow-startup-https",
    "allow-research-ssh",
    "allow-building-sensors",
    "deny-startup-to-building",
    "deny-research-to-building",
}


def load_yaml(path):
    import yaml

    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def make_plan(intent, topo, backup, acl_mode):
    """Build a consistent plan from the C1 intent and C3 topology."""
    tenants = {t["name"]: t for t in intent["tenant"]}

    underlay = ipaddress.ip_network(topo["underlay"]["network"])
    switches = [s["name"] for s in topo["underlay"]["switch"]]

    if backup == "bond" and len(switches) < 2:
        raise ValueError("Bond mode requires at least two underlay switches.")

    hvs = {}

    for hv in topo["hypervisor"]:
        last = int(ipaddress.ip_address(hv["underlay-ip"])) & 255

        hvs[hv["name"]] = {
            "ip": hv["underlay-ip"],
            "cidr": f"{hv['underlay-ip']}/{underlay.prefixlen}",
            "uplinks": list(hv["uplink"]),
            "link_ip": {
                sw: str(
                    underlay.network_address + 256 * (k + 1) + last
                )
                for k, sw in enumerate(switches)
            },
        }

    eps = {}

    for ep in topo["endpoint"]:
        tenant_name = ep["tenant"]

        if tenant_name not in tenants:
            raise ValueError(
                f"Endpoint {ep['name']} references unknown tenant {tenant_name}"
            )

        if ep["hypervisor"] not in hvs:
            raise ValueError(
                f"Endpoint {ep['name']} references unknown hypervisor "
                f"{ep['hypervisor']}"
            )

        tenant = tenants[tenant_name]
        vni = int(tenant["vni"])
        prefix = ipaddress.ip_network(tenant["subnet"]).prefixlen
        last = int(ipaddress.ip_address(ep["ip"])) & 255

        eps[ep["name"]] = {
            "tenant": tenant_name,
            "vni": vni,
            "hv": ep["hypervisor"],
            "ip": ep["ip"],
            "cidr": f"{ep['ip']}/{prefix}",
            "mac": (
                f"02:{(vni >> 16) & 255:02x}:"
                f"{(vni >> 8) & 255:02x}:"
                f"{vni & 255:02x}:00:{last:02x}"
            ),
        }

    policies = [
        p for p in intent.get("policy", [])
        if p["name"] in SELECTED_POLICIES
    ]

    found = {p["name"] for p in policies}
    missing = SELECTED_POLICIES - found

    if missing:
        raise ValueError(
            "Missing required C1 policies: " + ", ".join(sorted(missing))
        )

    return {
        "backup": backup,
        "acl": acl_mode,
        "switches": switches,
        "mtu": int(topo["underlay"]["mtu"]),
        "hvs": hvs,
        "eps": eps,
        "tenants": tenants,
        "policies": policies,
    }


def uplink_port(hv, sw):
    return f"{hv}-{sw}"


def vtep_dev(hv, plan):
    if plan["backup"] == "bond":
        return "bond0"
    return None


def run(node, commands, title):
    """Run commands on a Mininet node and print their output."""
    print(f"\n*** {title}")

    for command in commands:
        print(f"  {command}")
        output = node.cmd(command).strip()

        if output:
            print(f"      {output}")


def start_hv_ovs(node, hv):
    """Start a private OVS instance for one hypervisor."""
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


def underlay_commands(plan, hv):
    """Configure the hypervisor's underlay connectivity."""
    hypervisor = plan["hvs"][hv]
    mtu = plan["mtu"]
    commands = []

    if plan["backup"] == "bond":
        commands.append(
            "ip link add bond0 type bond mode active-backup miimon 100"
        )

        for sw in hypervisor["uplinks"]:
            port = uplink_port(hv, sw)
            commands.append(f"ip link set {port} down")
            commands.append(f"ip link set {port} master bond0")

        primary = uplink_port(hv, hypervisor["uplinks"][0])

        commands.append(
            f"ip link set bond0 type bond primary {primary}"
        )
        commands.append(f"ip link set bond0 mtu {mtu}")
        commands.append("ip link set bond0 up")
        commands.append(
            f"ip addr add {hypervisor['cidr']} dev bond0"
        )

    else:
        commands.append(
            f"ip addr add {hypervisor['ip']}/32 dev lo"
        )
        commands.append(
            "sysctl -qw net.ipv4.conf.all.ignore_routes_with_linkdown=1"
        )
        commands.append(
            "sysctl -qw net.ipv4.conf.all.rp_filter=0 "
            "net.ipv4.conf.default.rp_filter=0"
        )

        for sw in hypervisor["uplinks"]:
            port = uplink_port(hv, sw)
            commands.append(
                f"ip addr add {hypervisor['link_ip'][sw]}/24 dev {port}"
            )
            commands.append(f"ip link set {port} mtu {mtu} up")

        for other, other_hv in plan["hvs"].items():
            if other == hv:
                continue

            for index, sw in enumerate(hypervisor["uplinks"]):
                metric = 10 * (index + 1)

                commands.append(
                    f"ip route add {other_hv['ip']}/32 "
                    f"via {other_hv['link_ip'][sw]} "
                    f"dev {uplink_port(hv, sw)} metric {metric}"
                )

    return commands


def tenant_commands(plan, hv, tenant_name):
    """Create one tenant's VXLAN and local bridge/OVS bridge."""
    tenant = plan["tenants"][tenant_name]
    vni = int(tenant["vni"])

    linux_bridge = f"br{vni}"
    vxlan = f"vxlan{vni}"
    local_ip = plan["hvs"][hv]["ip"]
    device = vtep_dev(hv, plan)

    commands = []

    if plan["acl"] == "openflow":
        db = f"--db=unix:/tmp/ovs_{hv}/db.sock"
        ovs_bridge = f"{hv}-br{vni}"

        commands.append(
            f"ovs-vsctl {db} --may-exist add-br {ovs_bridge} "
            f"-- set bridge {ovs_bridge} "
            "datapath_type=netdev protocols=OpenFlow13"
        )
        commands.append(f"ip link set {ovs_bridge} up")

        commands.append(
            f"ip link add {vxlan} type vxlan id {vni} "
            f"local {local_ip} dstport 4789"
            + (f" dev {device}" if device else "")
        )
        commands.append(f"ip link set {vxlan} up")
        commands.append(
            f"ovs-vsctl {db} --may-exist add-port {ovs_bridge} {vxlan}"
        )

        for ep, endpoint in plan["eps"].items():
            if endpoint["hv"] == hv and endpoint["tenant"] == tenant_name:
                port = f"{hv}-{ep}"
                commands.append(f"ip link set {port} up")
                commands.append(
                    f"ovs-vsctl {db} --may-exist add-port "
                    f"{ovs_bridge} {port}"
                )

    else:
        commands.append(f"ip link add {linux_bridge} type bridge")
        commands.append(f"ip link set {linux_bridge} up")

        commands.append(
            f"ip link add {vxlan} type vxlan id {vni} "
            f"local {local_ip} dstport 4789"
            + (f" dev {device}" if device else "")
        )
        commands.append(f"ip link set {vxlan} master {linux_bridge}")
        commands.append(f"ip link set {vxlan} up")

        for ep, endpoint in plan["eps"].items():
            if endpoint["hv"] == hv and endpoint["tenant"] == tenant_name:
                port = f"{hv}-{ep}"
                commands.append(
                    f"ip link set {port} master {linux_bridge}"
                )
                commands.append(f"ip link set {port} up")

    # Add remote VTEPs for endpoints belonging to this tenant.
    remote_hypervisors = sorted({
        endpoint["hv"]
        for endpoint in plan["eps"].values()
        if endpoint["tenant"] == tenant_name
        and endpoint["hv"] != hv
    })

    for remote_hv in remote_hypervisors:
        commands.append(
            f"bridge fdb append 00:00:00:00:00:00 "
            f"dev {vxlan} dst {plan['hvs'][remote_hv]['ip']}"
        )

    return commands


def build(plan):
    """Build the Mininet network and tenant overlay."""
    net = Mininet(controller=None, switch=LinuxBridge)

    switches = {
        name: net.addSwitch(name)
        for name in plan["switches"]
    }

    for hv in plan["hvs"]:
        net.addHost(hv, ip=None)

    for ep in plan["eps"]:
        net.addHost(ep, ip=None)

    # Connect hypervisors to underlay switches.
    for hv, hypervisor in plan["hvs"].items():
        for sw in hypervisor["uplinks"]:
            net.addLink(
                hv,
                switches[sw],
                intfName1=uplink_port(hv, sw),
            )

    # Connect the two underlay switches for the bond topology.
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

    # Disable IPv6 for this IPv4-focused lab.
    for name in [*plan["hvs"], *plan["eps"]]:
        net.get(name).cmd(
            "sysctl -qw "
            "net.ipv6.conf.all.disable_ipv6=1 "
            "net.ipv6.conf.default.disable_ipv6=1"
        )

    # Set underlay switch MTUs.
    for switch in switches.values():
        for interface in switch.intfList():
            if interface.name != "lo":
                switch.cmd(
                    f"ip link set {interface.name} mtu {plan['mtu']}"
                )

    # Set hypervisor uplink MTUs.
    for hv, hypervisor in plan["hvs"].items():
        for sw in hypervisor["uplinks"]:
            net.get(hv).cmd(
                f"ip link set {uplink_port(hv, sw)} "
                f"mtu {plan['mtu']}"
            )

    # Configure underlay on each hypervisor.
    for hv in plan["hvs"]:
        run(
            net.get(hv),
            underlay_commands(plan, hv),
            f"Underlay ({plan['backup']}) on {hv}",
        )

    # Configure endpoint interfaces and MAC addresses.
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
            f"ip link set {ep_port} address {endpoint['mac']} mtu "
            f"{TENANT_MTU}; "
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
            commands.extend(
                tenant_commands(plan, hv, tenant_name)
            )

        run(
            net.get(hv),
            commands,
            (
                f"VTEP commands on {hv} "
                f"({plan['hvs'][hv]['ip']}), "
                f"tenants: {', '.join(hosted_tenants)}"
            ),
        )

        # Disable multicast snooping for Linux tenant bridges.
        if plan["acl"] != "openflow":
            for tenant_name in hosted_tenants:
                vni = plan["tenants"][tenant_name]["vni"]
                net.get(hv).cmd(
                    f"ip link set br{vni} type bridge "
                    "mcast_snooping 0; "
                    f"ip link set br{vni} multicast off"
                )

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

        subprocess.run(
            ["rm", "-rf", directory],
            check=False,
        )

    subprocess.run(
        "rm -f /var/run/openvswitch/hv*.mgmt "
        "/var/run/openvswitch/hv*.snoop",
        shell=True,
        check=False,
    )
