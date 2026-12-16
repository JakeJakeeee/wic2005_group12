"""
C3 OpenFlow 1.3 ACL implementation using Open vSwitch (IPv4 + IPv6).

Enforces the same five C1 policies as static_acl.py for both IPv4 and IPv6:
1. Startup -> Startup: TCP 443 permitted.
2. Research -> Research: TCP 22 permitted.
3. Building Systems -> Building Systems: UDP 514 permitted.
4. Startup -> Building Systems: all IPv4 and IPv6 traffic denied.
5. Research -> Building Systems: all IPv4 and IPv6 traffic denied.

ARP and ICMPv6 Neighbor Discovery (Types 135/136) are permitted at priority 400.
All remaining IPv4 and IPv6 traffic is denied by default at priority 10.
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
    """Install dual-stack OpenFlow 1.3 ACL flows on one tenant's OVS bridge."""
    tenant = plan["tenants"][tenant_name]
    bridge = f"{hv}-br{tenant['vni']}"
    source_v6 = tenant.get("ipv6-subnet")

    # Clear old flows before installing the new policy.
    commands.append(f"ovs-ofctl -O OpenFlow13 del-flows {bridge}")

    # Priority 400: L2/L3 neighbor resolution (ARP for IPv4, ICMPv6 NS/NA for IPv6).
    commands.append(
        f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
        "priority=400,arp,actions=normal"
    )
    if source_v6:
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            "priority=400,icmp6,icmp_type=135,actions=normal"
        )
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            "priority=400,icmp6,icmp_type=136,actions=normal"
        )

    # Priority 300: Explicit deny guardrails.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name or policy["action"] != "deny":
            continue

        dest_tenant = plan["tenants"][policy["dest-tenant"]]
        dest_v4 = dest_tenant["subnet"]
        dest_v6 = dest_tenant.get("ipv6-subnet")
        protocol = policy.get("protocol", "any")

        if protocol == "any":
            match_v4 = f"ip,nw_dst={dest_v4}"
            match_v6 = f"ipv6,ipv6_dst={dest_v6}" if dest_v6 else None
        elif protocol == "tcp":
            match_v4 = f"tcp,nw_dst={dest_v4}"
            match_v6 = f"tcp6,ipv6_dst={dest_v6}" if dest_v6 else None
        elif protocol == "udp":
            match_v4 = f"udp,nw_dst={dest_v4}"
            match_v6 = f"udp6,ipv6_dst={dest_v6}" if dest_v6 else None
        else:
            raise ValueError(f"Unsupported deny protocol: {protocol}")

        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=300,{match_v4},actions=drop"
        )
        if match_v6:
            commands.append(
                f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
                f"priority=300,{match_v6},actions=drop"
            )

    # Priority 200: Permitted service rules.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name or policy["action"] != "permit":
            continue

        protocol = policy.get("protocol")
        port = policy.get("port")

        if protocol not in ("tcp", "udp") or port is None:
            raise ValueError(f"Unsupported permit policy: {policy['name']}")

        src_tenant = plan["tenants"][policy["source-tenant"]]
        dst_tenant = plan["tenants"][policy["dest-tenant"]]

        src_v4, dst_v4 = src_tenant["subnet"], dst_tenant["subnet"]
        src_v6, dst_v6 = src_tenant.get("ipv6-subnet"), dst_tenant.get("ipv6-subnet")
        port = int(port)

        # IPv4 forward and return flows.
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=200,{protocol},"
            f"nw_src={src_v4},nw_dst={dst_v4},tp_dst={port},actions=normal"
        )
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            f"priority=200,{protocol},"
            f"nw_src={dst_v4},nw_dst={src_v4},tp_src={port},actions=normal"
        )

        # IPv6 forward and return flows (tcp6 / udp6).
        if src_v6 and dst_v6:
            proto6 = f"{protocol}6"
            commands.append(
                f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
                f"priority=200,{proto6},"
                f"ipv6_src={src_v6},ipv6_dst={dst_v6},tp_dst={port},actions=normal"
            )
            commands.append(
                f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
                f"priority=200,{proto6},"
                f"ipv6_src={dst_v6},ipv6_dst={src_v6},tp_src={port},actions=normal"
            )

    # Priority 10: Default-deny all remaining IPv4 and IPv6 traffic.
    commands.append(
        f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
        "priority=10,ip,actions=drop"
    )
    if source_v6:
        commands.append(
            f"ovs-ofctl -O OpenFlow13 add-flow {bridge} "
            "priority=10,ipv6,actions=drop"
        )


def apply_acl_openflow(net, plan):
    """
    Apply dual-stack OpenFlow ACLs to every tenant bridge on every hypervisor.

    Returns ACL installation time in milliseconds.
    """
    actual_policies = {policy["name"] for policy in plan["policies"]}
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
            _add_tenant_flows(commands, hv, tenant_name, plan)

        if commands:
            _execute(node, commands, f"OpenFlow 1.3 ACL (IPv4+IPv6) on {hv}")

    elapsed_ms = (time.perf_counter() - start_time) * 1000
    print(f"\nOpenFlow ACL installation completed in {elapsed_ms:.2f} ms")
    return elapsed_ms
