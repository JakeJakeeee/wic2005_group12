"""
C3 Static ACL implementation using nftables (IPv4 + IPv6).

Applies the five selected C1 policies to endpoint-facing
interfaces on every hypervisor.

Rules (enforced for both IPv4 and IPv6):
1. Startup -> Startup: TCP destination port 443 permitted.
2. Research -> Research: TCP destination port 22 permitted.
3. Building Systems -> Building Systems: UDP destination port 514 permitted.
4. Startup -> Building Systems: all IPv4 and IPv6 traffic denied.
5. Research -> Building Systems: all IPv4 and IPv6 traffic denied.

ARP and ICMPv6 Neighbor Discovery (NS/NA) are permitted.
All other traffic is denied by default (chain policy drop).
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
    """Execute nftables commands on one hypervisor."""
    print(f"\n*** {title}")

    for command in commands:
        print(f"  {command}")
        output = node.cmd(command).strip()

        if output:
            print(f"      {output}")

        if "Error:" in output or "syntax error" in output.lower():
            raise RuntimeError(
                f"nftables command failed on {node.name}: {command}\n{output}"
            )


def _build_endpoint_rules(ep, endpoint, plan):
    """Create dual-stack ingress ACL rules for one endpoint interface."""
    tenant_name = endpoint["tenant"]
    tenant = plan["tenants"][tenant_name]
    source_v4 = tenant["subnet"]
    source_v6 = tenant.get("ipv6-subnet")

    interface = f"{endpoint['hv']}-{ep}"
    chain = f"in_{ep}"

    commands = [
        (
            f"nft add chain netdev c3_acl {chain} "
            f"'{{ type filter hook ingress device {interface} "
            f"priority 0; policy drop; }}'"
        ),
        # IPv4 ARP for L2 address resolution.
        f"nft add rule netdev c3_acl {chain} "
        "ether type arp counter accept",
    ]

    # IPv6 Neighbor Discovery (NS / NA) for L2 address resolution.
    if source_v6:
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            "ip6 nexthdr icmpv6 icmpv6 type nd-neighbor-solicit counter accept"
        )
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            "ip6 nexthdr icmpv6 icmpv6 type nd-neighbor-advert counter accept"
        )

    # Apply explicit deny rules first.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name or policy["action"] != "deny":
            continue

        dest_tenant = plan["tenants"][policy["dest-tenant"]]
        dest_v4 = dest_tenant["subnet"]
        dest_v6 = dest_tenant.get("ipv6-subnet")
        protocol = policy.get("protocol", "any")

        if protocol == "any":
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip daddr {dest_v4} counter drop"
            )
            if dest_v6:
                commands.append(
                    f"nft add rule netdev c3_acl {chain} "
                    f"ip6 daddr {dest_v6} counter drop"
                )
        else:
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip daddr {dest_v4} ip protocol {protocol} counter drop"
            )
            if dest_v6:
                commands.append(
                    f"nft add rule netdev c3_acl {chain} "
                    f"ip6 daddr {dest_v6} ip6 nexthdr {protocol} counter drop"
                )

    # Apply permitted service rules.
    for policy in plan["policies"]:
        if policy["source-tenant"] != tenant_name or policy["action"] != "permit":
            continue

        protocol = policy.get("protocol")
        port = policy.get("port")

        if protocol not in ("tcp", "udp") or port is None:
            raise ValueError(f"Unsupported permit policy: {policy['name']}")

        dest_tenant = plan["tenants"][policy["dest-tenant"]]
        dest_v4 = dest_tenant["subnet"]
        dest_v6 = dest_tenant.get("ipv6-subnet")
        port = int(port)

        # IPv4 forward and return traffic.
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            f"ip saddr {source_v4} ip daddr {dest_v4} "
            f"{protocol} dport {port} counter accept"
        )
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            f"ip saddr {dest_v4} ip daddr {source_v4} "
            f"{protocol} sport {port} counter accept"
        )

        # IPv6 forward and return traffic.
        if source_v6 and dest_v6:
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip6 saddr {source_v6} ip6 daddr {dest_v6} "
                f"{protocol} dport {port} counter accept"
            )
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip6 saddr {dest_v6} ip6 daddr {source_v6} "
                f"{protocol} sport {port} counter accept"
            )

    return commands


def apply_acl_static(net, plan):
    """
    Apply dual-stack nftables ACLs to all endpoint-facing interfaces.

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

        commands = [
            "nft delete table netdev c3_acl 2>/dev/null || true",
            "nft add table netdev c3_acl",
        ]

        for ep, endpoint in plan["eps"].items():
            if endpoint["hv"] != hv:
                continue

            commands.extend(_build_endpoint_rules(ep, endpoint, plan))

        _execute(node, commands, f"Static ACL (nftables IPv4+IPv6) on {hv}")

    elapsed_ms = (time.perf_counter() - start_time) * 1000
    print(f"\nStatic ACL installation completed in {elapsed_ms:.2f} ms")
    return elapsed_ms
