
"""
C3 OpenFlow ACL implementation using Open vSwitch.

Enforces the same five C1 policies as static_acl.py.

1. Startup -> Startup: TCP 443 permitted.
2. Research -> Research: TCP 22 permitted.
3. Building Systems -> Building Systems: UDP 514 permitted.
4. Startup -> Building Systems: all IPv4 traffic denied.
5. Research -> Building Systems: all IPv4 traffic denied.

ARP is permitted. All other IPv4 traffic is denied by default.
"""

import time


REQUIRED_POLICIES = {
    "allow-startup-https",
    "allow-research-ssh",
    "allow-building-sensors",
    "deny-startup-to-building",
    "deny-research-to-building",
}


def _execute(node, commands, title):
    """Execute OpenFlow commands on one hypervisor."""
    print(f"\n*** {title}")

    for command in commands:
        print(f"  {command}")
        output = node.cmd(command).strip()

        if output:
            print(f"      {output}")

        if "Error" in output or "error:" in output.lower():
            raise RuntimeError(
                f"OpenFlow command failed on {node.name}: "
                f"{command}\n{output}"
            )


def _add_tenant_flows(commands, hv, tenant_name, plan):
    """Install ACL flows on one tenant's OVS bridge."""

    tenant = plan["tenants"][tenant_name]
    bridge = f"{hv}-br{tenant['vni']}"

    # Clear old flows before installing the new policy.
    commands.append(
        f"ovs-ofctl -O OpenFlow13 del-flows {bridge}"
    )

    # Permit ARP so endpoints can resolve MAC addresses.
    commands.append(
        f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
        "priority=400,arp,actions=normal"
    )

    # Install explicit deny rules first.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name:
            continue

        if policy["action"] != "deny":
            continue

        destination_subnet = plan["tenants"][
            policy["dest-tenant"]
        ]["subnet"]

        protocol = policy.get("protocol", "any")

        if protocol == "any":
            match = (
                f"ip,nw_dst={destination_subnet}"
            )
        elif protocol == "tcp":
            match = (
                f"tcp,nw_dst={destination_subnet}"
            )
        elif protocol == "udp":
            match = (
                f"udp,nw_dst={destination_subnet}"
            )
        else:
            raise ValueError(
                f"Unsupported deny protocol: {protocol}"
            )

        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=300,{match},actions=drop"
        )

    # Install permitted service rules.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name:
            continue

        if policy["action"] != "permit":
            continue

        protocol = policy.get("protocol")
        port = policy.get("port")

        if protocol not in ("tcp", "udp") or port is None:
            raise ValueError(
                f"Unsupported permit policy: {policy['name']}"
            )

        source_subnet = plan["tenants"][
            policy["source-tenant"]
        ]["subnet"]

        destination_subnet = plan["tenants"][
            policy["dest-tenant"]
        ]["subnet"]

        port = int(port)

        # Forward traffic to the permitted service.
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=200,{protocol},"
            f"nw_src={source_subnet},"
            f"nw_dst={destination_subnet},"
            f"tp_dst={port},actions=normal"
        )

        # Return traffic from the permitted service.
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=200,{protocol},"
            f"nw_src={destination_subnet},"
            f"nw_dst={source_subnet},"
            f"tp_src={port},actions=normal"
        )

    # Default-deny all remaining IPv4 traffic.
    commands.append(
        f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
        "priority=10,ip,actions=drop"
    )


def apply_acl_openflow(net, plan):
    """
    Apply OpenFlow ACLs to every tenant bridge on every hypervisor.

    Returns ACL installation time in milliseconds.
    """

    actual_policies = {
        policy["name"] for policy in plan["policies"]
    }

    missing = REQUIRED_POLICIES - actual_policies

    if missing:
        raise ValueError(
            "Missing C1 policies in network plan: "
            + ", ".join(sorted(missing))
            + ". Check SELECTED_POLICIES in network_builder.py."
        )

    start_time = time.perf_counter()

    for hv in plan["hvs"]:
        node = net.get(hv)

        hosted_tenants = sorted({
            endpoint["tenant"]
            for endpoint in plan["eps"].values()
            if endpoint["hv"] == hv
        })

        commands = []

        for tenant_name in hosted_tenants:
            _add_tenant_flows(
                commands,
                hv,
                tenant_name,
                plan,
            )

        if commands:
            _execute(
                node,
                commands,
                f"OpenFlow 1.3 ACL on {hv}",
            )

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    print(
        f"\nOpenFlow ACL installation completed "
        f"in {elapsed_ms:.2f} ms"
    )

    return elapsed_ms
