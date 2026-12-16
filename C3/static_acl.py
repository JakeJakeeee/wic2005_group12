
"""
C3 Static ACL implementation using nftables.

Applies the five selected C1 policies to endpoint-facing
interfaces on every hypervisor.

Rules:
1. Startup -> Startup: TCP destination port 443 permitted.
2. Research -> Research: TCP destination port 22 permitted.
3. Building Systems -> Building Systems: UDP destination port 514 permitted.
4. Startup -> Building Systems: all IPv4 traffic denied.
5. Research -> Building Systems: all IPv4 traffic denied.

All other IPv4 traffic is denied by default.
ARP is permitted for normal tenant network operation.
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
    """Create ingress ACL rules for one endpoint interface."""

    tenant_name = endpoint["tenant"]
    source_subnet = plan["tenants"][tenant_name]["subnet"]

    interface = f"{endpoint['hv']}-{ep}"
    chain = f"in_{ep}"

    commands = [
        (
            f"nft add chain netdev c3_acl {chain} "
            f"'{{ type filter hook ingress device {interface} "
            f"priority 0; policy drop; }}'"
        ),

        # ARP is needed for normal IPv4 neighbour discovery.
        f"nft add rule netdev c3_acl {chain} "
        "ether type arp counter accept",
    ]

    # Apply deny rules first.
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
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip daddr {destination_subnet} counter drop"
            )
        else:
            commands.append(
                f"nft add rule netdev c3_acl {chain} "
                f"ip daddr {destination_subnet} "
                f"{protocol} counter drop"
            )

    # Apply permitted service rules.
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

        destination_subnet = plan["tenants"][
            policy["dest-tenant"]
        ]["subnet"]

        port = int(port)

        # Forward traffic: destination service port.
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            f"ip saddr {source_subnet} "
            f"ip daddr {destination_subnet} "
            f"{protocol} dport {port} counter accept"
        )

        # Return traffic: source service port.
        commands.append(
            f"nft add rule netdev c3_acl {chain} "
            f"ip saddr {destination_subnet} "
            f"ip daddr {source_subnet} "
            f"{protocol} sport {port} counter accept"
        )

    # The chain policy is drop, so all other traffic is denied.
    return commands


def apply_acl_static(net, plan):
    """
    Apply nftables ACLs to all endpoint-facing interfaces.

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

        commands = [
            "nft delete table netdev c3_acl 2>/dev/null || true",
            "nft add table netdev c3_acl",
        ]

        for ep, endpoint in plan["eps"].items():
            if endpoint["hv"] != hv:
                continue

            commands.extend(
                _build_endpoint_rules(ep, endpoint, plan)
            )

        _execute(
            node,
            commands,
            f"Static ACL (nftables) on {hv}",
        )

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    print(
        f"\nStatic ACL installation completed "
        f"in {elapsed_ms:.2f} ms"
    )

    return elapsed_ms
