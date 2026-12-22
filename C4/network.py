"""Read and change C2 uplinks, queues and supported C3 OpenFlow rules."""
from contextlib import ExitStack
import json
import re
import shlex
import time


SUPPORTED_BOND_MODES = ("balance-tlb", "active-backup")


def bond_settings(data, ports):
    """Report an unfamiliar mode even if Linux omits the fields needed for TLB."""
    # Linux reports the mode in use. The C2 plan tells us which mode we want.
    mode = data["mode"]
    if not isinstance(mode, str) or not mode:
        raise RuntimeError("Missing or invalid bond mode")
    # Keep the name for drift reports even when C4 cannot safely restore this mode.
    if mode not in SUPPORTED_BOND_MODES:
        return {"mode": mode}
    primary = data.get("primary", "none")
    if primary not in [*ports, "none"]:
        raise RuntimeError(f"Unsupported bond configuration {data}")
    return dict(mode=mode, primary=primary, miimon=int(data["miimon"]),
                hash=data["xmit_hash_policy"], dynamic=int(data["tlb_dynamic_lb"]))


def unsupported_bonds(config):
    """A deployment must be able to restore every bond it might change."""
    return [f"{path} ({settings['mode']})" for path, settings in config.items()
            if path.endswith("/bond") and settings["mode"] not in SUPPORTED_BOND_MODES]


# Clear the old preference for sw1 so both links can share uploads after a repair.
# ip link requires a named primary. Ask Linux for no primary (index zero)
# over rtnetlink in the hypervisor namespace. The shared /sys may show the host.
CLEAR_PRIMARY = """
import socket, struct
def attr(kind, value):
    return struct.pack('HH', len(value)+4, kind) + value + bytes(-len(value) % 4)
primary = attr(11, struct.pack('I', 0))  # IFLA_BOND_PRIMARY
linkinfo = attr(18, attr(1, b'bond\\0') + attr(2, primary))
body = struct.pack('BBHiII', 0, 0, 0, socket.if_nametoindex('bond0'), 0, 0) + linkinfo
with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as sock:
    sock.settimeout(3)
    sock.sendto(struct.pack('IHHII', 16+len(body), 16, 5, 1, 0) + body, (0, 0))
    reply = sock.recv(4096)
    if struct.unpack_from('H', reply, 4)[0] != 2 or struct.unpack_from('i', reply, 16)[0]:
        raise RuntimeError('Linux refused to clear bond primary: ' + repr(reply))
"""


def classes(text):
    """Normalize tc class show and C2's class add commands to integer kbit/s."""
    # For example, 100Mbit and 100000Kbit describe the same speed.
    def rate(value):
        number, unit = re.fullmatch(r"([\d.]+)([kmg]?)bit", value.lower()).groups()
        return round(float(number) * {"": .001, "k": 1, "m": 1000, "g": 1000000}[unit])

    # Class 1:1 limits the whole link. Calls use 1:10 and other traffic uses 1:20.
    result = {}
    for line in text.splitlines():
        fields = line.split()
        if "htb" not in fields or "rate" not in fields:
            raise RuntimeError(f"Unexpected queue {line}")
        name = fields[fields.index("classid" if "classid" in fields else "htb") + 1]
        parent = fields[fields.index("parent") + 1] if "parent" in fields else "1:"
        if name in result or parent != ("1:" if name == "1:1" else "1:1"):
            raise RuntimeError(f"Unexpected class hierarchy {line}")
        result[name] = {key: rate(fields[fields.index(key)+1]) for key in ("rate", "ceil")}
        if name != "1:1":
            result[name]["prio"] = int(fields[fields.index("prio")+1])
    if set(result) != {"1:1", "1:10", "1:20"}:
        raise RuntimeError("Expected the three C2 HTB classes")
    return result


def filter_key(command):
    """Convert C2's u8/u16/u32 matches to the aligned 32-bit words printed by tc."""
    # Linux displays the same packet fields differently when we read the filters back.
    command = command.replace("match ip protocol 17 0xff", "match u8 17 0xff at 9")
    words = []
    for bits, value, mask, offset in re.findall(r"match u(\d+) (\w+) (\w+) at (\d+)", command):
        shift = 32 - int(bits) - 8 * (int(offset) % 4)
        words.append((int(offset) & ~3, int(value, 0) << shift, int(mask, 0) << shift))
    if len(words) != 6 or not command.endswith("flowid 1:10"):
        raise RuntimeError("Unsupported C2 priority filter")
    return tuple(sorted(words))


def filter_handles(text, expected):
    """Return the exact handles we own. Never delete an entire filter chain."""
    found = {}
    for block in re.split(r"(?m)^filter ", text.strip()):
        if not block:
            continue
        if not re.match(r"protocol ip pref 1 u32\b", block):
            raise RuntimeError(f"Unexpected tc filter {block}")
        if "flowid" not in block and "match" not in block:
            continue  # tc also prints the classifier and hash table headers
        handle = re.search(r"\bfh ([0-9a-f]+::[0-9a-f]+)\b", block)
        words = tuple(sorted((int(pos), int(value, 16), int(mask, 16)) for value, mask, pos
                             in re.findall(r"match ([\da-f]+)/([\da-f]+) at (\d+)", block)))
        if (not handle or not re.search(r"\bflowid 1:10\b", block)
                or words not in expected or expected[words] in found or "action " in block):
            raise RuntimeError(f"Unrecognized or duplicate priority rule {block}")
        found[expected[words]] = handle[1]
    return found


def flow_key(rule):
    """Ignore counters and match ordering while retaining the exact match and action."""
    rule = re.sub(r"=(?:32768|0x8000)/(?:32768|0x8000)(?=[, ])", "=0x8000/0x8000", rule.lower())
    rule = re.sub(r"\budp_(src|dst)=", r"tp_\1=", rule)
    match, action = rule.split("actions=")
    return tuple(sorted(match.rstrip(" ,").split(","))), action.strip()


def flows(text):
    result = set()
    for line in text.splitlines():
        if "actions=" not in line:
            continue
        if "priority=" not in line or not re.search(r"\btable=0,", line):
            raise RuntimeError(f"Unexpected OpenFlow rule {line}")
        # Skip changing packet counters so normal traffic never looks like a rule change.
        result.add(flow_key(line[line.index("priority="):]))
    if not result:
        raise RuntimeError("Missing OpenFlow rules")
    return result


def tenant_rules(plan, hv, tenant):
    """Reuse C3's renderer, excluding the command that clears a whole bridge."""
    from C3 import openflow_acl

    commands = []
    openflow_acl._add_tenant_flows(commands, hv, tenant, plan)
    return [cmd.split()[-1] for cmd in commands if " add-flow " in cmd]


class Network:
    def __init__(self, net, plan):
        from C2 import build_network as c2
        from C3 import network_builder as nb

        self.net, self.plan = net, plan
        self.command = lambda hv, cmd: nb.checked(net.get(hv), cmd)
        self.ports = {}
        self.filters = {}
        self.protected = {}
        self.calls = {}
        self.bridges = {}
        # Remember the exact C3 rules for formerly managed ports so a YAML
        # removal can be planned, verified and rolled back from live state.
        self.services = {}
        self.changed_services = set()
        for hv, data in plan["hvs"].items():
            self.ports[hv] = [c2.uplink_port(hv, sw) for sw in data["uplinks"]]
            for port in self.ports[hv]:
                commands = c2.priority_filters(port, plan["priority"][0])
                self.filters[port] = dict(zip(("ipv4-src", "ipv4-dst", "ipv6-src", "ipv6-dst"), commands))
            tenants = {e["tenant"] for e in plan["eps"].values() if e["hv"] == hv}
            for tenant in sorted(tenants):
                # Startup and research share IP addresses. Each tenant's VNI selects a separate bridge.
                bridge = f"{hv}-br{plan['tenants'][tenant]['vni']}"
                self.bridges[hv, bridge] = tenant
                self.protected[hv, bridge] = set()
                for rule in tenant_rules(plan, hv, tenant):
                    if tenant == "startup" and re.search(r",tp_(src|dst)=5004,", rule):
                        self.calls.setdefault((hv, bridge), []).append(rule)
                    else:
                        self.protected[hv, bridge].add(flow_key(rule))
        if len(self.calls) != 2 or any(len(v) != 6 for v in self.calls.values()):
            raise RuntimeError("Expected C3's two dual-stack startup ACLs")

    def extra_rules(self, plan):
        """Group new service rules by tenant, even when two subnets overlap."""
        from C3.network_builder import SELECTED_POLICIES

        wanted = {tenant: [] for tenant in self.bridges.values()}
        for policy in plan["policies"]:
            if policy["name"] in SELECTED_POLICIES:
                continue
            tenant = policy["source-tenant"]
            service = (tenant, policy["protocol"], policy["port"])
            if tenant not in wanted:
                raise ValueError(f"No running bridge for {tenant}")
            if service not in self.services:
                # C3 emits the same matches on both ends of the overlay.
                hv = next(h for (h, _), t in self.bridges.items() if t == tenant)
                rules = tenant_rules({**plan, "policies": [policy]}, hv, tenant)
                permits = [r for r in rules if r.startswith("priority=200,")]
                if not permits:
                    raise ValueError(f"C3 generated no rules for {service}")
                self.services[service] = permits
            wanted[tenant].extend(self.services[service])
        return {f"{hv}/{bridge}/acl": sorted(wanted[tenant])
                for (hv, bridge), tenant in self.bridges.items()}

    def desired(self, plan):
        # Build the settings we want from the validated plan without touching Mininet.
        from C2 import build_network as c2

        result = {}
        for hv, ports in self.ports.items():
            result[f"{hv}/bond"] = dict(mode=plan["bond_mode"], primary="none",
                                        miimon=100, hash="layer3+4", dynamic=0)
            for port in ports:
                commands = c2.uplink_qos_commands(plan, port)
                result[f"{hv}/{port}/queues"] = classes("\n".join(commands[1:4]))
                result[f"{hv}/{port}/priority"] = sorted(self.filters[port])
        for (hv, bridge), rules in self.calls.items():
            result[f"{hv}/{bridge}/call"] = sorted(rules)
        result.update(self.extra_rules(plan))
        return result

    def handles(self, hv, port):
        keys = {filter_key(cmd): label for label, cmd in self.filters[port].items()}
        return filter_handles(self.command(hv, f"tc filter show dev {port} parent 1:"), keys)

    def has_queues(self, hv, port):
        root = self.command(hv, f"tc qdisc show dev {port}")
        if re.search(r"^qdisc noqueue 0: root\b", root):
            return False
        if not re.search(r"^qdisc htb 1: root .*default (?:0x)?20\b", root):
            raise RuntimeError(f"Unmanaged queue on {port}. Cannot safely replace it.")
        return True

    def acl_rules(self, hv, bridge):
        table = flows(self.command(hv, f"ovs-ofctl -O OpenFlow13 dump-flows {bridge}"))
        tenant = self.bridges[hv, bridge]
        calls = [r for r in self.calls.get((hv, bridge), []) if flow_key(r) in table]
        extra = [r for (owner, _, _), rules in self.services.items() if owner == tenant
                 for r in rules if flow_key(r) in table]
        if table - {flow_key(r) for r in calls + extra} != self.protected[hv, bridge]:
            raise RuntimeError(f"{bridge} has unrelated ACL drift. Refusing to replace its rules.")
        return {"call": sorted(calls), "acl": sorted(extra)}

    def read(self):
        # Read the live settings again each time so we can spot changes made outside C4.
        result = {}
        for hv, ports in self.ports.items():
            bond = json.loads(self.command(hv, "ip -j -d link show dev bond0"))[0]
            result[f"{hv}/bond"] = bond_settings(bond["linkinfo"]["info_data"], ports)
            report = self.command(hv, "cat /proc/net/bonding/bond0")
            # Expect three 'up' entries for bond0 and its two uplinks.
            if (set(re.findall(r"Slave Interface: (\S+)", report)) != set(ports)
                    or report.count("MII Status: up") != 3 or bond["mtu"] != self.plan["mtu"]):
                raise RuntimeError(f"{hv} needs two healthy bond members and the C2 MTU")
            if self.plan["hvs"][hv]["cidr"] not in self.command(hv, "ip -o -4 addr show dev bond0").split():
                raise RuntimeError(f"{hv} missing bond address")
            for port in ports:
                if not self.has_queues(hv, port):
                    result[f"{hv}/{port}/queues"] = {}
                    result[f"{hv}/{port}/priority"] = []
                    continue
                result[f"{hv}/{port}/queues"] = classes(self.command(hv, f"tc class show dev {port}"))
                result[f"{hv}/{port}/priority"] = sorted(self.handles(hv, port))
        for hv, bridge in self.protected:
            vni = bridge.split("-br")[-1]
            tunnel = f"vxlan{vni}"
            link = self.command(hv, f"ip -d -o link show dev {tunnel}")
            local = self.plan["hvs"][hv]["ip"]
            # Some course iproute2 builds print a stray 'fan-map' after the VNI.
            if (not re.search(rf"\bvxlan id {vni}(?:fan-map)?\s", link)
                    or not all(part in link for part in (f"local {local} ", "dev bond0 ", "dstport 4789"))):
                raise RuntimeError(f"Unexpected {hv} VXLAN configuration {link}")
            attached = self.command(hv, f"ovs-vsctl --db=unix:/tmp/ovs_{hv}/db.sock list-ports {bridge}")
            endpoints = {f"{hv}-{name}" for name, ep in self.plan["eps"].items()
                         if ep["hv"] == hv and str(ep["vni"]) == vni}
            if set(attached.split()) != endpoints | {tunnel}:
                raise RuntimeError(f"Unexpected ports on {bridge} {attached}")
            rules = self.acl_rules(hv, bridge)
            result[f"{hv}/{bridge}/acl"] = rules["acl"]
            if (hv, bridge) in self.calls:
                result[f"{hv}/{bridge}/call"] = rules["call"]
        return result

    def change_bond(self, hv, settings):
        if settings["mode"] not in SUPPORTED_BOND_MODES:
            raise ValueError(f"Unsupported bond mode {settings['mode']}")
        run = lambda cmd: self.command(hv, cmd)
        # Leave bond0 in place. VXLAN depends on its interface index.
        run("ip link set bond0 down")
        for port in self.ports[hv]:
            if json.loads(run(f"ip -j link show dev {port}"))[0].get("master") == "bond0":
                run(f"ip link set {port} nomaster")
            run(f"ip link set {port} down")
        cmd = (f"ip link set bond0 type bond mode {settings['mode']} miimon {settings['miimon']} "
               f"xmit_hash_policy {settings['hash']}")
        if settings["mode"] == "balance-tlb":
            cmd += f" tlb_dynamic_lb {settings['dynamic']}"
        else:
            # Linux accepts this option only in TLB mode. Restore it before switching back.
            run(f"ip link set bond0 type bond mode balance-tlb tlb_dynamic_lb {settings['dynamic']}")
        run(cmd)
        run("python3 -B -c " + shlex.quote(CLEAR_PRIMARY))
        for port in self.ports[hv]:
            run(f"ip link set {port} master bond0")
        if settings["primary"] != "none":
            run(f"ip link set bond0 type bond primary {settings['primary']}")
        run(f"ip link set bond0 mtu {self.plan['mtu']}")
        run("ip link set bond0 up")
        for _ in range(30):
            if run("cat /proc/net/bonding/bond0").count("MII Status: up") == 3:
                return
            time.sleep(.1)
        raise RuntimeError(f"{hv} bond did not recover")

    def write(self, path, value):
        # For example, hv1/hv1-sw1/priority selects the call filters on one uplink.
        hv, *parts = path.split("/")
        if parts == ["bond"]:
            self.change_bond(hv, value)
            return
        dev, kind = parts
        if kind == "priority":
            handles = self.handles(hv, dev)
            for label in handles.keys() - set(value):
                self.command(hv, f"tc filter del dev {dev} parent 1: protocol ip pref 1 "
                                 f"handle {handles[label]} u32")
            for label in sorted(set(value) - handles.keys()):
                self.command(hv, self.filters[dev][label])
        elif kind == "queues":
            if not value:
                # Only rollback to an observed noqueue device may remove our root.
                if self.has_queues(hv, dev):
                    self.command(hv, f"tc qdisc del dev {dev} root")
                return
            if self.has_queues(hv, dev):
                current = classes(self.command(hv, f"tc class show dev {dev}"))
            else:
                from C2 import build_network as c2
                self.command(hv, c2.uplink_qos_commands(self.plan, dev)[0])
                current = {}
            for name, queue in value.items():
                if current.get(name) == queue:
                    continue
                parent = "1:" if name == "1:1" else "1:1"
                priority = f" prio {queue['prio']}" if "prio" in queue else ""
                operation = "change" if current else "add"
                self.command(hv, f"tc class {operation} dev {dev} parent {parent} classid {name} "
                             f"htb rate {queue['rate']}kbit ceil {queue['ceil']}kbit{priority} quantum 1514")
        elif kind in ("call", "acl"):
            current = set(self.acl_rules(hv, dev)[kind])
            if kind == "acl":
                delta = current.symmetric_difference(value)
                for service, rules in self.services.items():
                    if service[0] == self.bridges[hv, dev] and delta.intersection(rules):
                        self.changed_services.add(service)
            # Remove obsolete rules and add missing ones. Leave all matching rules in place.
            for rule in sorted(current - set(value)):
                match = rule.split(",actions=")[0]
                self.command(hv, f"ovs-ofctl -O OpenFlow13 --strict del-flows {dev} {match}")
            for rule in sorted(set(value) - current):
                self.command(hv, f"ovs-ofctl -O OpenFlow13 add-flow {dev} {rule}")
        else:
            raise ValueError(path)

    def call_allowed(self, snapshot, src, dst, key):
        """The request and its specific return rule must exist at both ends."""
        needed = ",udp," if key == "ip" else ",udp6,"
        sender, client = self.plan["eps"][dst][key], self.plan["eps"][src][key]
        for node, bridge in self.calls:
            rules = [r for r in snapshot[f"{node}/{bridge}/call"] if needed in r]
            request = any(",tp_dst=5004," in r for r in rules)
            reply = any(",tp_src=5004," in r and f"_src={sender}," in r and
                        f"_dst={client}," in r for r in rules)
            if not request or not reply:
                return False
        return True

    def service_checks(self, snapshot):
        """Check current permits and actively test that removed ports are blocked."""
        for service, rules in self.services.items():
            tenant, proto, port = service
            hosts = [name for name, ep in self.plan["eps"].items() if ep["tenant"] == tenant]
            tables = {}
            for host in hosts:
                ep = self.plan["eps"][host]
                hv = ep["hv"]
                tables[host] = snapshot[f"{hv}/{hv}-br{ep['vni']}/acl"]
            if service not in self.changed_services and not any(set(rules).intersection(t) for t in tables.values()):
                continue
            for key, family in (("ip", proto), ("ipv6", proto + "6")):
                needed = {r for r in rules if f",{family}," in r}
                if not needed or len(hosts) != 2:
                    raise RuntimeError(f"Expected two endpoints and dual-stack rules for {service}")
                # Start at a missing bridge on rollback so C3 can see its drop counter.
                missing = [host for host in hosts if not needed.issubset(tables[host])]
                src, dst = hosts
                if missing == [dst]:
                    src, dst = dst, src
                yield key, src, dst, proto, port, not missing

    def verify(self, snapshot):
        """Exercise C3 on both address families with real listeners and captures."""
        from C3 import acl_tests as acl

        services = acl.service_pairs(self.plan)
        startup, video, research, building = services
        checks = list(self.service_checks(snapshot))
        listeners = {dst: {"tcp": {startup[3], research[3]}, "udp": {video[3], building[3]}}
                     for _, dst, _, _ in services}
        for _, _, dst, proto, port, _ in checks:
            listeners.setdefault(dst, {"tcp": set(), "udp": set()})[proto].add(port)
        results = []
        hv = self.plan["eps"][video[0]]["hv"]
        ports = self.ports[hv]
        priority = all(len(snapshot[f"{hv}/{port}/priority"]) == 4 for port in ports)

        def priority_sent():
            # Only the source hypervisor can count packets leaving st1.
            total = 0
            for port in ports:
                text = self.command(hv, f"tc -s class show dev {port}")
                sent = re.search(r"(?m)^class htb 1:10\s[^\n]*\n\s*Sent \d+ bytes (\d+) pkt", text)
                if not sent:
                    raise RuntimeError(f"Missing priority statistics on {port}")
                total += int(sent[1])
            return total

        with ExitStack() as cleanup:
            for dst, ports_by_type in listeners.items():
                proc = acl.start_services(self.net.get(dst), sorted(ports_by_type["tcp"]),
                                          sorted(ports_by_type["udp"]))
                cleanup.callback(acl.stop_process, proc)
            for key, family in acl.FAMILIES:
                for pair in services:
                    src, dst, proto, port = pair
                    if pair == video and not self.call_allowed(snapshot, src, dst, key):
                        # Verify a pre-existing block during rollback as well as the normal permit.
                        ip = self.plan["eps"][dst][key]
                        acl.require_service(self.net.get(dst), proto, ip, port)
                        result = acl.probe(self.net.get(src), proto, ip, port)
                        acl.check(results, f"{family} previous call block", result == "TIMEOUT")
                        continue
                    # Compare queue counters before and after the call probe to check it got priority.
                    if pair == video and priority:
                        before = priority_sent()
                    acl.check_delivery(results, self.net, self.plan, src, dst, key, proto, port,
                                       f"{family} {src} to {dst} {proto}/{port}")
                    if pair == video and priority:
                        acl.check(results, f"{family} call used the priority queue", priority_sent() > before)
                for address, src, dst, proto, port, allowed in checks:
                    if address != key:
                        continue
                    label = f"{family} {src} to {dst} {proto}/{port}"
                    if allowed:
                        acl.check_delivery(results, self.net, self.plan, src, dst, key, proto, port,
                                           label + " allowed")
                    else:
                        acl.check_denied(results, self.net, self.plan, label + " blocked",
                                         src, dst, key, proto, port)
                for src, dst, proto, port, guard in [
                        (research[0], research[1], "udp", video[3], False),
                        (startup[0], startup[1], "tcp", research[3], False),
                        (startup[0], building[1], "tcp", startup[3], True),
                        (research[0], building[1], "tcp", research[3], True)]:
                    acl.check_denied(results, self.net, self.plan, f"{family} {src} to {dst} {port} blocked",
                                     src, dst, key, proto, port, building=guard)
        if not results or any(not ok for _, ok, _ in results):
            raise RuntimeError("C3 connectivity or isolation failed")
        self.changed_services.clear()
