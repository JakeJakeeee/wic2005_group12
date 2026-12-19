"""
C3 Static ACL implementation using nftables (IPv4 + IPv6).

Applies the six selected C1 policies to endpoint-facing
interfaces on every hypervisor.

Rules (enforced for both IPv4 and IPv6):
1. Startup -> Startup: TCP destination port 443 permitted.
2. Startup -> Startup: UDP destination port 5004 permitted (video call).
3. Research -> Research: TCP destination port 22 permitted.
4. Building Systems -> Building Systems: UDP destination port 514 permitted.
5. Startup -> Building Systems: all IPv4 and IPv6 traffic denied.
6. Research -> Building Systems: all IPv4 and IPv6 traffic denied.

ARP and ICMPv6 Neighbor Discovery (NS/NA) are permitted.
All other traffic is denied by default (chain policy drop).
"""

import time

from C3.network_builder import SELECTED_POLICIES, checked, run, udp_reply_pairs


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

        for family, key, src, dst in (
            ("ip", "ip", source_v4, dest_v4),
            ("ip6", "ipv6", source_v6, dest_v6),
        ):
            if not src or not dst:
                continue
            rule = f"nft add rule netdev c3_acl {chain} {family}"
            commands.append(
                f"{rule} saddr {src} {family} daddr {dst} {protocol} dport {port} counter accept"
            )
            if protocol == "tcp":
                # A reply must carry ACK, including the initial SYN-ACK.
                commands.append(
                    f"{rule} saddr {dst} {family} daddr {src} tcp sport {port} "
                    "tcp flags & ack == ack counter accept"
                )
            else:
                for sender, client in udp_reply_pairs(plan, tenant_name, key):
                    if sender == endpoint[key]:
                        commands.append(
                            f"{rule} saddr {sender} {family} daddr {client} udp sport {port} "
                            "udp dport >= 32768 counter accept"
                        )

    # A visible counter lets denied-port tests confirm an actual ACL drop.
    commands.append(f"nft add rule netdev c3_acl {chain} counter drop")
    return commands


def apply_acl_static(net, plan):
    """
    Apply dual-stack nftables ACLs to all endpoint-facing interfaces.

    Returns ACL installation time in milliseconds.
    """
    actual_policies = {policy["name"] for policy in plan["policies"]}
    missing = SELECTED_POLICIES - actual_policies

    if missing:
        raise ValueError(
            "Missing C1 policies in network plan: "
            + ", ".join(sorted(missing))
            + ". Check SELECTED_POLICIES in network_builder.py."
        )

    start_time = time.perf_counter()

    for hv in plan["hvs"]:
        node = net.get(hv)

        commands = []
        if "table netdev c3_acl" in checked(node, "nft list tables").splitlines():
            commands.append("nft delete table netdev c3_acl")
        commands.append("nft add table netdev c3_acl")

        for ep, endpoint in plan["eps"].items():
            if endpoint["hv"] != hv:
                continue

            commands.extend(_build_endpoint_rules(ep, endpoint, plan))

        run(node, commands, f"Static ACL (nftables IPv4+IPv6) on {hv}")

    elapsed_ms = (time.perf_counter() - start_time) * 1000
    print(f"\nStatic ACL installation completed in {elapsed_ms:.2f} ms")
    return elapsed_ms
