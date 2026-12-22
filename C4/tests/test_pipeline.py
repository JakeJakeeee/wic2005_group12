"""Offline tests. No test here creates a Mininet network or changes a link."""
from contextlib import contextmanager
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import yaml
from C2 import validate
from C4 import network, pipeline
from C4.gnmi_server import Target, connect
from C4.tests import lab


TLS = all(importlib.util.find_spec(m) for m in ("grpc", "pygnmi")) and shutil.which("openssl")


def archived():
    if os.getenv("C4_BASELINE"):
        return Path(os.environ["C4_BASELINE"])
    if not shutil.which("git") or not Path(".git").exists():
        raise unittest.SkipTest("Set C4_BASELINE to the c7d03ea ZIP")
    return io.BytesIO(subprocess.check_output([
        "git", "-c", f"safe.directory={Path.cwd().as_posix()}", "archive",
        "--format=zip", "c7d03ea", *lab.BASELINE]))


@contextmanager
def builders():
    # The pure renderers import Mininet at module load. Stub those imports only.
    modules = {f"mininet.{name}": Mock() for name in ("cli", "log", "net", "nodelib")}
    with patch.dict(sys.modules, modules):
        from C3 import network_builder
        yield network_builder


# Check which input files C4 accepts and whether invalid input stops deployment early.
class ConfigTests(unittest.TestCase):
    def test_archive_and_builder_compatibility(self):
        old = yaml.safe_load(lab.archive_files(archived())["C2/topology.yaml"])
        intent = validate.load_yaml(validate.INTENT_FILE)
        new = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        self.assertEqual(lab.layout(old), lab.layout(new))
        self.assertEqual([], validate.check_python(intent, old))
        with builders() as nb:
            initial, plan = [nb.make_plan(intent, t, "bond", "openflow") for t in (old, new)]
            self.assertEqual(initial["eps"], plan["eps"])
            self.assertEqual(initial["policies"], plan["policies"])
            self.assertIn("mode active-backup", nb.underlay_commands(initial, "hv1")[0])
            self.assertIn("mode balance-tlb", nb.underlay_commands(plan, "hv1")[0])
            live = network.Network(None, plan)
            desired = live.desired(plan)
            self.assertEqual(17, sum(not k.endswith("/acl") for k in desired))
            self.assertEqual([v for k, v in desired.items() if k.endswith("/acl")], [[]] * 6)
            self.assertEqual(6, len(desired["hv1/hv1-br100/call"]))
            for family in ("ip", "ipv6"):
                self.assertTrue(live.call_allowed(desired, "st1", "st2", family))
                self.assertFalse(live.call_allowed({**desired, "hv1/hv1-br100/call": []},
                                                   "st1", "st2", family))
            self.assertEqual(4, len(desired["hv2/hv2-sw2/priority"]))
            self.assertEqual(100000, desired["hv3/hv3-sw1/queues"]["1:1"]["rate"])
            for commands in live.filters.values():
                self.assertEqual(4, len(set(map(network.filter_key, commands.values()))))

    def test_archive_rejects_substitution(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for name in lab.BASELINE:
                archive.writestr(name, "substituted")
        with self.assertRaisesRegex(ValueError, "does not match"):
            lab.archive_files(stream)

    @unittest.skipUnless(shutil.which("yanglint"), "yanglint required")
    def test_real_current_and_historical_validation(self):
        intent, _ = pipeline.check()
        lab.historical(archived(), intent)
        for bad_case in ("bad-low-mtu", "bad-active-backup", "bad-calls-not-priority"):
            self.assertFalse(validate.validate(f"C2/tests/{bad_case}.yaml"))
        bad = subprocess.run([sys.executable, "-B", "C1/validate.py",
                              "C1/tests/bad-cross-tenant.yaml"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        self.assertTrue(bad.stdout.startswith("[REJECTED]"))

    def test_rejected_and_tool_error_both_stop_before_get(self):
        client = Mock()
        with patch.object(validate, "validate", return_value=False):
            with self.assertRaises(pipeline.Rejected):
                pipeline.run("apply", client, Mock())
        with patch.object(validate, "validate", side_effect=RuntimeError("missing tool")):
            with self.assertRaisesRegex(RuntimeError, "missing tool"):
                pipeline.run("apply", client, Mock())
        client.get.assert_not_called()
        client.set.assert_not_called()

    def test_c4_queue_limits_after_c2_validation(self):
        topology = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        for change in ({"uplink-mbps": 1}, {"priority-traffic": [{"name": "a"}, {"name": "b"}]}):
            draft = deepcopy(topology)
            draft["underlay"].update(change)
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "topology.yaml"
                path.write_text(yaml.safe_dump(draft), encoding="utf8")
                with (patch.object(validate, "DEFAULT_TOPOLOGY", str(path)),
                      patch.object(validate, "validate", return_value=True)):
                    with self.assertRaisesRegex(pipeline.Rejected, "one priority rule"):
                        pipeline.check()

    def test_unsupported_layout(self):
        topology = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        changed = deepcopy(topology)
        changed["underlay"]["uplink-mbps"] = 80
        self.assertEqual(lab.layout(topology), lab.layout(changed))
        changed["endpoint"][0]["ip"] = "10.83.10.55"
        self.assertNotEqual(lab.layout(topology), lab.layout(changed))


class LabStartupTests(unittest.TestCase):
    """Use real C3 plans, but simulate Mininet, traffic and the gNMI connection."""

    def setUp(self):
        self.nb = self.enterContext(builders())
        from C3 import openflow_acl

        self.intent = validate.load_yaml(validate.INTENT_FILE)
        self.topology = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        plan = self.nb.make_plan(self.intent, self.topology, "bond", "openflow")
        self.intent["policy"] = plan["policies"]
        self.live = network.Network(None, plan)
        self.actual = self.live.desired(plan)
        self.live.verify = Mock()
        self.live.write = Mock(side_effect=self.actual.__setitem__)
        self.enterContext(patch.object(pipeline, "check", return_value=(self.intent, self.topology)))
        self.history = self.enterContext(patch.object(lab, "historical"))
        self.build = self.enterContext(patch.object(self.nb, "build"))
        self.enterContext(patch.object(self.nb, "cleanup_ovs"))
        self.enterContext(patch.object(openflow_acl, "apply_acl_openflow"))
        self.enterContext(patch.object(lab, "Network", return_value=self.live))
        self.enterContext(patch.object(lab.experiment, "check_udp"))
        connection = self.enterContext(patch.object(lab, "connect"))
        self.client = connection.return_value.__enter__.return_value
        self.client.get.side_effect = lambda **kwargs: deepcopy(self.actual)
        self.output = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))

    def start(self, args, command):
        with patch("builtins.input", side_effect=[command, "exit"]):
            lab.session(lab.parse_args(args), None)
        self.client.set.assert_not_called()
        self.build.return_value.stop.assert_called_once()
        return self.build.call_args.args[0]

    def test_current_start_needs_no_archive_or_set(self):
        initial = self.start([], "apply")
        self.history.assert_not_called()
        self.assertEqual(initial["bond_mode"], "balance-tlb")
        self.assertEqual(initial["uplink_mbps"], self.topology["underlay"]["uplink-mbps"])
        self.assertTrue(initial["priority"])
        self.live.verify.assert_called_once_with(self.actual)
        self.assertIn("APPLY - zero Set requests", self.output.getvalue())
        self.client.get.assert_called_with(health=True)

    def test_current_start_rejects_missing_priority(self):
        self.actual["hv1/hv1-sw1/priority"] = []
        with self.assertRaisesRegex(RuntimeError, "starting configuration"):
            self.start([], "plan")
        self.client.set.assert_not_called()
        self.build.return_value.stop.assert_called_once()

    def test_current_start_leaves_extra_permits_for_apply(self):
        self.intent["policy"].append({"name": "web", "source-tenant": "startup",
                                      "dest-tenant": "startup", "action": "permit",
                                      "protocol": "tcp", "port": 8080})
        initial = self.start([], "plan")
        self.assertEqual(len(initial["policies"]), 6)
        self.assertIn("PLAN - 2 changed settings", self.output.getvalue())

    def historical_start(self, original):
        self.history.return_value = yaml.safe_load(lab.archive_files(archived())["C2/topology.yaml"])
        for hv, ports in self.live.ports.items():
            self.actual[f"{hv}/bond"].update(mode="active-backup", primary=ports[0])
            for port in ports:
                self.actual[f"{hv}/{port}/priority"] = []
                if original:
                    self.actual[f"{hv}/{port}/queues"] = {}
        args = ["--baseline", "demo.zip"]
        if original:
            args.append("--original")
        initial = self.start(args, "plan")
        self.history.assert_called_once_with("demo.zip", self.intent)
        self.assertEqual(initial["bond_mode"], "active-backup")
        self.assertEqual(initial["uplink_mbps"], None if original else 100)
        self.assertIn(f"PLAN - {17 if original else 9} changed settings", self.output.getvalue())

    def test_baseline_start(self):
        self.historical_start(False)

    def test_original_start(self):
        self.historical_start(True)

    def test_original_requires_baseline(self):
        with patch("sys.stderr", new_callable=io.StringIO) as error, self.assertRaises(SystemExit) as exc:
            lab.parse_args(["--original"])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--original requires --baseline", error.getvalue())


# Check that C3 generates the right rules for the intended tenant on both IPv4 and IPv6.
class PolicyTests(unittest.TestCase):
    def setUp(self):
        nb = self.enterContext(builders())
        self.intent = validate.load_yaml(validate.INTENT_FILE)
        self.topology = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        plan = nb.make_plan(self.intent, self.topology, "bond", "openflow")
        self.intent["policy"] = plan["policies"]
        self.live = network.Network(Mock(), plan)
        self.base = self.live.desired(plan)
        self.web = {"name": "startup-web", "source-tenant": "startup", "dest-tenant": "startup",
                    "protocol": "tcp", "port": 8080, "action": "permit"}
        self.paths = ["hv1/hv1-br100/acl", "hv2/hv2-br100/acl"]

    def render(self, *extras):
        intent = {**self.intent, "policy": self.intent["policy"] + list(extras)}
        pipeline.check_policies(intent)
        return lab.render_live(self.live, self.intent, self.topology, intent, self.topology)

    def test_protected_and_invalid_services(self):
        for change in ({"action": "deny"}, {"dest-tenant": "research"},
                       {"dest-tenant": "building-systems"}, {"protocol": "any"},
                       {"port": None}, {"port": 0}, {"port": 65536}, {"port": 443},
                       {"port": 22}, {"source-tenant": "research", "dest-tenant": "research",
                                      "protocol": "udp", "port": 5004}):
            with self.subTest(change=change), self.assertRaises(pipeline.Rejected):
                self.render({**self.web, **change})
        with self.assertRaisesRegex(pipeline.Rejected, "Duplicate"):
            self.render(self.web, {**self.web, "name": "again"})
        with self.assertRaisesRegex(pipeline.Rejected, "Missing protected"):
            pipeline.check_policies({"tenant": self.intent["tenant"]})
        for p in self.intent["policy"]:
            others = [x for x in self.intent["policy"] if x != p]
            with self.assertRaisesRegex(pipeline.Rejected, "Missing protected"):
                pipeline.check_policies({**self.intent, "policy": others})
            with self.assertRaisesRegex(pipeline.Rejected, "Cannot change"):
                pipeline.check_policies({**self.intent, "policy": others + [{**p, "port": 1234}]})

    @unittest.skipUnless(shutil.which("yanglint"), "yanglint required")
    def test_policy_yaml_with_real_validators(self):
        # Use the actual C1 and C2 validators without changing the student's YAML.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "intent.yaml"
            intent = deepcopy(self.intent)
            intent["policy"].append(self.web)
            with patch.object(validate, "INTENT_FILE", str(path)):
                path.write_text(yaml.safe_dump(intent), encoding="utf8")
                self.assertEqual(pipeline.check()[0], intent)
                draft, candidate = pipeline.policy_edit(
                    "policy modify startup tcp 8080 8081", intent, path.read_bytes())
                pipeline.validate_candidate(draft, candidate, self.topology)
                self.assertEqual(validate.load_yaml(path), intent)
                self.web["dest-tenant"] = "research"
                path.write_text(yaml.safe_dump(intent), encoding="utf8")
                client = Mock()
                with self.assertRaisesRegex(pipeline.Rejected, "C1 or C2"):
                    pipeline.run("apply", client, Mock())
                client.get.assert_not_called()
                client.set.assert_not_called()

    def test_extra_policy_does_not_enable_layout_changes(self):
        intent = deepcopy(self.intent)
        intent["policy"].append(self.web)
        intent["tenant"][0]["vni"] += 1
        with self.assertRaisesRegex(ValueError, "cannot change"):
            lab.render_live(self.live, self.intent, self.topology, intent, self.topology)

    def test_dual_stack_scoping_and_plan(self):
        target = self.render(self.web)
        self.assertEqual(list(pipeline.differences(self.base, target)), self.paths)
        for path in self.paths:
            rules = target[path]
            self.assertEqual(len(rules), 4)
            self.assertEqual(sum("tcp_flags=+ack" in r for r in rules), 2)
            self.assertEqual(sum(",tcp6," in r for r in rules), 2)
        udp = {**self.web, "name": "dns", "protocol": "udp", "port": 5353,
               "source-tenant": "research", "dest-tenant": "research"}
        both = self.render(self.web, udp)
        for path, rules in pipeline.differences(target, both).items():
            self.assertIn("-br200/acl", path)
            self.assertEqual(len(rules), 6)
            self.assertEqual(sum("tp_dst=0x8000/0x8000" in r for r in rules), 4)
        self.assertEqual(len(pipeline.differences(target, both)), 2)
        self.assertEqual(both, self.render(udp, self.web))
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            pipeline.show_plan(target, self.render({**self.web, "port": 8081}))
        self.assertRegex(output.getvalue(), r"- priority=200,tcp,.*tp_dst=8080")
        self.assertRegex(output.getvalue(), r"\+ priority=200,tcp6,.*tp_dst=8081")

    def test_live_rule_readback_edit_removal_and_drift(self):
        path = self.paths[0]
        original = set(network.tenant_rules(self.live.plan, "hv1", "startup"))
        table = original.copy()

        def ovs(hv, cmd):
            self.assertEqual(hv, "hv1")
            if "dump-flows" in cmd:
                return "\n".join("cookie=0, table=0, " + r.replace(",actions=", " actions=")
                                 for r in table)
            rule = cmd.split()[-1]
            if " add-flow hv1-br100 " in cmd:
                self.assertNotIn(rule, table)
                table.add(rule)
            else:
                self.assertIn("--strict del-flows hv1-br100 priority=200,", cmd)
                table.remove(rule + ",actions=normal")

        self.live.command = Mock(side_effect=ovs)
        for proto, port in (("tcp", 8080), ("tcp", 8081), ("udp", 5353)):
            wanted = self.render({**self.web, "protocol": proto, "port": port})[path]
            self.live.write(path, wanted)
            self.assertEqual(table, original | set(wanted))
            self.assertEqual(self.live.acl_rules("hv1", "hv1-br100")["acl"], wanted)
            table.remove(wanted[0])
            self.live.command.reset_mock()
            self.live.write(path, wanted)
            self.assertEqual(self.live.command.call_count, 2)  # one read, one repair
            self.assertEqual(table, original | set(wanted))
        self.live.write(path, self.render()[path])
        self.assertEqual(table, original)
        table.add("priority=200,tcp,tp_dst=7777,actions=normal")
        with self.assertRaisesRegex(RuntimeError, "unrelated ACL drift"):
            self.live.write(path, [])

    def test_verify_new_port_and_deny_removed_port(self):
        from C3 import acl_tests as acl
        self.render(self.web)
        target = self.render({**self.web, "port": 8081})
        self.live.changed_services.add(("startup", "tcp", 8080))
        for port in self.live.ports["hv1"]:
            target[f"hv1/{port}/priority"] = []
        with patch.object(acl, "start_services") as start, patch.object(acl, "stop_process"), \
                patch.object(acl, "check_delivery") as allow, patch.object(acl, "check_denied") as deny:
            allow.side_effect = lambda results, *args: results.append(("delivery", True, ""))
            self.live.verify(target)
            self.assertTrue(any(8080 in c.args[1] and 8081 in c.args[1] for c in start.call_args_list))
            for key in ("ip", "ipv6"):
                self.assertTrue(any(c.args[3:8] == ("st1", "st2", key, "tcp", 8081)
                                    for c in allow.call_args_list))
                self.assertTrue(any(c.args[4:9] == ("st1", "st2", key, "tcp", 8080)
                                    for c in deny.call_args_list))
            start.side_effect = RuntimeError("service unavailable")
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                self.live.verify(target)

    def test_policy_transaction_rollback_and_repair(self):
        live = FakeNetwork()
        live.data = self.render(self.web)
        before = live.read()
        wanted = self.render({**self.web, "port": 8081})
        target = Target(live, lambda: wanted)

        def commit():
            actual = live.read()
            target.apply(pipeline.differences(actual, wanted),
                         pipeline.digest([actual, wanted]), lambda: True)

        live.verify.side_effect = [RuntimeError("traffic"), None]
        with self.assertRaisesRegex(RuntimeError, "restored and verified"):
            commit()
        self.assertEqual(live.data, before)
        live.verify.side_effect = None
        commit()
        self.assertEqual(live.data, wanted)
        lab.fault(live, "fault remove-extra-acl")
        self.assertEqual(list(pipeline.differences(live.data, wanted)), self.paths[:1])
        commit()
        self.assertFalse(pipeline.differences(live.data, wanted))
        wanted = self.render()
        commit()
        self.assertEqual(live.data, self.base)

    @unittest.skipUnless(TLS, "requires grpcio, pygnmi and openssl")
    def test_extra_acl_over_gnmi(self):
        live = FakeNetwork()
        live.data = deepcopy(self.base)
        intent = deepcopy(self.intent)

        def render(current, topology):
            return lab.render_live(self.live, self.intent, self.topology, current, topology)

        def check():
            pipeline.check_policies(intent)
            return intent, self.topology

        target = Target(live, lambda: render(*check()))
        with patch.object(pipeline, "check", side_effect=check), connect(target, 0) as client:
            for edit in (self.web, {**self.web, "port": 8081}, None):
                intent["policy"] = self.intent["policy"] + ([edit] if edit else [])
                before = len(live.writes)
                with patch("sys.stdout", new_callable=io.StringIO):
                    self.assertEqual(pipeline.run("apply", client, render, lambda _: "apply"), 2)
                    self.assertEqual(pipeline.run("apply", client, render, self.fail), 0)
                self.assertEqual(live.writes[before:], self.paths)
            self.assertEqual(client.get(), self.base)


# Use sample Linux command output to test how C4 reads bonds, queues and OpenFlow rules.
class LinuxTests(unittest.TestCase):
    def test_read_full_live_shape_and_vxlan_drift(self):
        with builders() as nb:
            plan = nb.make_plan(validate.load_yaml(validate.INTENT_FILE),
                                validate.load_yaml(validate.DEFAULT_TOPOLOGY), "bond", "openflow")
            live = network.Network(None, plan)
            expected = live.desired(plan)
            from C3 import openflow_acl
            tables = {}
            for name, ep in plan["eps"].items():
                rules = []
                hv = ep["hv"]
                openflow_acl._add_tenant_flows(rules, hv, ep["tenant"], plan)
                tables[f"{hv}-br{ep['vni']}"] = [
                    f"vxlan{ep['vni']}\n{hv}-{name}",
                    "\n".join("cookie=0, table=0, " + r.split()[-1].replace(",actions=", " actions=")
                              for r in rules if " add-flow " in r)]

            def command(hv, cmd):
                dev = cmd.split()[-1]
                if cmd.startswith("ip -j"):
                    data = dict(mode="balance-tlb", miimon=100, xmit_hash_policy="layer3+4", tlb_dynamic_lb=0)
                    return json.dumps([dict(mtu=plan["mtu"], linkinfo=dict(info_data=data))])
                if cmd.startswith("cat"):
                    return "MII Status: up\n" + "".join(
                        f"Slave Interface: {port}\nMII Status: up\n" for port in live.ports[hv])
                if cmd.startswith("ip -o"):
                    return plan["hvs"][hv]["cidr"]
                if cmd.startswith("tc qdisc"):
                    return "qdisc htb 1: root refcnt 17 default 0x20"
                if cmd.startswith("tc class"):
                    return "\n".join(nb.c2_net.uplink_qos_commands(plan, dev)[1:4])
                if cmd.startswith("ip -d"):
                    return f"vxlan id {dev[5:]}fan-map local {plan['hvs'][hv]['ip']} dev bond0 dstport {port}"
                if cmd.startswith("ovs-"):
                    return tables[dev][int("dump-flows" in cmd)]
                self.fail(cmd)

            live.command = command
            live.handles = lambda hv, dev: live.filters[dev]
            port = 4789
            self.assertEqual(live.read(), expected)
            port = 4790
            with self.assertRaisesRegex(RuntimeError, "VXLAN"):
                live.read()

    def test_both_starting_points_and_queue_changes(self):
        with builders() as nb:
            plan = nb.make_plan(validate.load_yaml(validate.INTENT_FILE),
                                validate.load_yaml(validate.DEFAULT_TOPOLOGY), "bond", "openflow")
            live = network.Network(None, plan)
            desired = live.desired(plan)
            before = deepcopy(desired)
            for hv, ports in live.ports.items():
                before[f"{hv}/bond"] = dict(mode="active-backup", primary=ports[0], miimon=100)
                for port in ports:
                    before[f"{hv}/{port}/priority"] = []
            self.assertEqual(len(pipeline.differences(before, desired)), 9)
            for key in before:
                if key.endswith("/call"):
                    before[key] = []
                if key.endswith("/queues"):
                    before[key] = {}
            self.assertEqual(len(pipeline.differences(before, desired)), 17)
            live.command = Mock(return_value="qdisc noqueue 0: root refcnt 2")
            key = "hv1/hv1-sw1/queues"
            live.write(key, desired[key])
            calls = [c.args[1] for c in live.command.call_args_list]
            self.assertIn("tc qdisc add", calls[1])
            self.assertEqual(sum("tc class add" in c for c in calls), 3)
            live.command.return_value = "qdisc htb 1: root refcnt 17 default 0x20"
            live.write(key, {})
            live.command.assert_called_with("hv1", "tc qdisc del dev hv1-sw1 root")
            live.command.return_value = "qdisc fq 1: root"
            with self.assertRaises(RuntimeError):
                live.write(key, {})

    def test_bond_in_place_and_partial_restore(self):
        live = network.Network.__new__(network.Network)
        live.ports = {"hv1": ["hv1-sw1", "hv1-sw2"]}
        live.plan = {"mtu": 9000}
        def command(hv, cmd):
            if cmd.startswith("ip -j"):
                return json.dumps([{"master": "bond0"} if cmd.endswith("sw1") else {}])
            if "cat /proc" in cmd:
                return "MII Status: up\n" * 3
            return ""
        live.command = Mock(side_effect=command)
        live.change_bond("hv1", dict(mode="balance-tlb", miimon=100, primary="none",
                                      dynamic=0, hash="layer3+4"))
        commands = [c.args[1] for c in live.command.call_args_list]
        self.assertEqual(sum(" nomaster" in c for c in commands), 1)
        self.assertEqual(sum(" master bond0" in c for c in commands), 2)
        self.assertFalse(any("link del" in c or "bond primary hv" in c for c in commands))
        compile(network.CLEAR_PRIMARY, "clear_primary", "exec")

    def test_only_missing_call_flows_are_written(self):
        with builders() as nb:
            plan = nb.make_plan(validate.load_yaml(validate.INTENT_FILE),
                                validate.load_yaml(validate.DEFAULT_TOPOLOGY), "bond", "openflow")
            live = network.Network(None, plan)
            rules = []
            from C3 import openflow_acl
            openflow_acl._add_tenant_flows(rules, "hv1", "startup", plan)
            path = "hv1/hv1-br100/call"
            wanted = live.desired(plan)[path]
            remaining = [cmd.split()[-1] for cmd in rules if " add-flow " in cmd and wanted[0] not in cmd]
            table = "\n".join("cookie=0, table=0, " + r.replace(",actions=", " actions=") for r in remaining)
            live.command = Mock(return_value=table)
            live.write(path, wanted)
            self.assertEqual(live.command.call_count, 2)
            self.assertTrue(live.command.call_args.args[1].endswith("add-flow hv1-br100 " + wanted[0]))
            live.command.return_value = table.replace("actions=drop", "actions=normal")
            with self.assertRaisesRegex(RuntimeError, "unrelated ACL drift"):
                live.write(path, wanted)

    def test_bond_primary_and_hash(self):
        ports = ["hv1-sw1", "hv1-sw2"]
        data = dict(mode="balance-tlb", xmit_hash_policy="layer3+4", miimon=100, tlb_dynamic_lb=0)
        self.assertEqual(network.bond_settings(data, ports)["primary"], "none")
        data["primary"] = ports[0]
        self.assertEqual(network.bond_settings(data, ports)["primary"], ports[0])
        del data["tlb_dynamic_lb"]
        with self.assertRaises(KeyError):
            network.bond_settings(data, ports)

    def test_plan_shows_bond_details_and_priority_without_hiding_changes(self):
        actual = {"hv1/bond": {"mode": "active-backup", "primary": "hv1-sw1", "miimon": 100},
                  "hv1/hv1-sw1/priority": []}
        desired = {"hv1/bond": {"mode": "balance-tlb", "primary": "none", "miimon": 100},
                   "hv1/hv1-sw1/priority": ["ipv4-dst", "ipv6-dst"]}
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(pipeline.show_plan(actual, desired), desired)
        text = output.getvalue()
        self.assertIn("mode active-backup -> balance-tlb", text)
        self.assertIn("primary hv1-sw1 -> none", text)
        self.assertNotIn("miimon", text)
        self.assertIn("hv1/hv1-sw1/priority off -> ipv4-dst, ipv6-dst", text)

    def test_unfamiliar_mode_is_readable_but_never_written(self):
        live = network.Network.__new__(network.Network)
        live.command = Mock()
        for mode in ("balance-xor", "balance-rr", "802.3ad"):
            with self.subTest(mode=mode):
                # Other modes may omit the TLB-specific fields entirely.
                settings = network.bond_settings({"mode": mode}, ["hv1-sw1", "hv1-sw2"])
                self.assertEqual(settings["mode"], mode)
                with self.assertRaisesRegex(ValueError, "Unsupported bond mode"):
                    live.write("hv1/bond", settings)
        live.command.assert_not_called()

    def test_class_rates(self):
        out = """class htb 1:10 parent 1:1 prio 0 rate 10Mbit ceil 100Mbit burst 1600b
class htb 1:1 root rate 100Mbit ceil 100Mbit burst 1600b
class htb 1:20 parent 1:1 prio 1 rate 90000Kbit ceil 100Mbit burst 1600b"""
        self.assertEqual(network.classes(out)["1:20"], dict(rate=90000, ceil=100000, prio=1))
        with self.assertRaises(RuntimeError):
            network.classes("")

    def test_exact_filter(self):
        with builders() as nb:
            rule = nb.c2_net.priority_filters("hv1-sw1", dict(vni=100, protocol="udp", port=5004))[1]
        key = network.filter_key(rule)
        text = """filter protocol ip pref 1 u32 chain 0
filter protocol ip pref 1 u32 chain 0 fh 800: ht divisor 1
filter protocol ip pref 1 u32 chain 0 fh 800::800 order 2048 key ht 800 bkt 0 flowid 1:10 not_in_hw
  match 00110000/00ff0000 at 8
  match 000012b5/0000ffff at 20
  match 00006400/ffffff00 at 32
  match 08000000/ffff0000 at 48
  match 00000011/000000ff at 56
  match 138c0000/ffff0000 at 72"""
        self.assertEqual(network.filter_handles(text, {key: "dst"}), {"dst": "800::800"})
        for altered in (text.replace("138c", "138d"), text.replace("1:10", "1:20"), text + "\n" + text):
            with self.assertRaises(RuntimeError):
                network.filter_handles(altered, {key: "dst"})

    def test_openflow_exact_match(self):
        rule = "priority=200,udp,tp_src=5004,tp_dst=0x8000/0x8000,actions=normal"
        output = " cookie=0, table=0, n_packets=44, priority=200,udp,tp_dst=32768/32768,tp_src=5004 actions=NORMAL"
        self.assertEqual(network.flows(output), {network.flow_key(rule)})
        self.assertNotIn(network.flow_key(rule), network.flows(output.replace("NORMAL", "drop")))
        with self.assertRaises(RuntimeError):
            network.flows("no response")


# Keep settings in memory and record each write so tests can spot unnecessary changes.
class FakeNetwork:
    def __init__(self):
        self.data = {"hv1/bond": {"mode": "active-backup"}, "hv1/sw1/priority": []}
        self.writes = []
        self.verify = Mock()

    def read(self):
        return deepcopy(self.data)

    def write(self, key, value):
        self.writes.append(key)
        self.data[key] = value


class PolicyCommandTests(unittest.TestCase):
    """Exercise both the saved intent and the gNMI target using disposable inputs."""
    add = "policy add startup tcp 8080"

    def setUp(self):
        nb = self.enterContext(builders())
        self.intent = validate.load_yaml(validate.INTENT_FILE)
        self.topology = validate.load_yaml(validate.DEFAULT_TOPOLOGY)
        plan = nb.make_plan(self.intent, self.topology, "bond", "openflow")
        self.intent["policy"] = plan["policies"]
        self.renderer = network.Network(None, plan)
        self.live = FakeNetwork()
        self.live.data = self.renderer.desired(plan)
        self.before = self.live.read()
        # Policy commands edit this temporary copy so the project's real intent stays untouched.
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "teras.yaml"
        text = yaml.safe_dump(self.intent, sort_keys=False).replace("policy:", "policy:  # Keep this")
        self.original = ("# Test copy\n" + text).replace("\n", "\r\n").encode()
        self.path.write_bytes(self.original)
        self.enterContext(patch.object(validate, "INTENT_FILE", str(self.path)))
        self.enterContext(patch.object(validate, "validate", return_value=True))
        self.c1 = self.enterContext(patch.object(pipeline, "validate_intent", return_value=True))
        self.c2 = self.enterContext(patch.object(validate, "check_yang", return_value=(True, "")))
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.target = Target(self.live, lambda: self.render(*pipeline.check()))
        self.client = Mock()
        self.client.get.side_effect = lambda **kw: self.live.read()
        self.client.set.side_effect = lambda data, token: self.target.apply(data, token, lambda: True)

    def render(self, intent, topology):
        return lab.render_live(self.renderer, self.intent, self.topology, intent, topology)

    def execute(self, command, answer=lambda _: "apply"):
        return pipeline.run(command, self.client, self.render, answer)

    def test_commands_save_only_after_approval_and_repeat_without_writes(self):
        def approve(_):
            self.assertEqual(self.path.read_bytes(), self.original)
            self.client.set.assert_not_called()
            return "apply"

        self.assertEqual(self.execute(self.add, approve), 2)
        self.assertFalse(Path(self.c1.call_args.args[0]).exists())
        self.assertIn(b"policy:  # Keep this\r\n", self.path.read_bytes())
        self.assertEqual(yaml.safe_load(self.path.read_bytes())["policy"][0]["port"], 8080)
        for command in (self.add, "policy modify startup tcp 8080 8081",
                        "policy remove startup tcp 8081"):
            if command != self.add:
                self.assertEqual(self.execute(command), 2)
            with patch.object(pipeline, "replace_intent") as save:
                self.assertEqual(self.execute(command, self.fail), 0)
                save.assert_not_called()
        self.assertEqual(self.client.set.call_count, 3)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.live.data, self.before)

    def test_invalid_and_protected_commands_stop_before_get(self):
        for command in ("policy", "policy add startup tcp", "policy add research udp 65536",
                        "policy add startup tcp -1", "policy add unknown udp 80",
                        "policy add startup any 80", "policy remove startup tcp 443",
                        "policy modify startup udp 5004 5005", "policy add startup tcp 22",
                        "policy modify research tcp 8010 8011", "policy add startup research tcp 80"):
            with self.subTest(command=command), self.assertRaises(pipeline.Rejected):
                self.execute(command)
        self.c1.return_value = False
        with self.assertRaisesRegex(pipeline.Rejected, "C1 rejected"):
            self.execute(self.add)
        self.c1.return_value = True
        self.c2.return_value = False, "C2 rejected"
        with self.assertRaisesRegex(pipeline.Rejected, "C2 rejected"):
            self.execute(self.add)
        self.c2.side_effect = RuntimeError("missing tool")
        with self.assertRaisesRegex(RuntimeError, "missing tool"):
            self.execute(self.add)
        self.client.get.assert_not_called()
        self.client.set.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_cancel_stale_input_and_pending_changes(self):
        with self.assertRaisesRegex(RuntimeError, "Cancelled"):
            self.execute(self.add, lambda _: "no")
        self.assertEqual(self.path.read_bytes(), self.original)

        def external_edit(_):
            self.path.write_bytes(self.original + b"# Another user\n")
            return "apply"

        with self.assertRaisesRegex(RuntimeError, "externally"):
            self.execute(self.add, external_edit)
        self.live.data["hv1/hv1-sw1/priority"] = []
        with self.assertRaisesRegex(pipeline.Rejected, "drift"):
            self.execute(self.add, self.fail)
        self.assertTrue(self.path.read_bytes().endswith(b"# Another user\n"))
        self.client.set.assert_not_called()

    def test_unsupported_bond_blocks_policy_before_yaml_write(self):
        self.live.data["hv3/bond"] = {"mode": "balance-xor"}
        with patch.object(pipeline, "replace_intent") as save:
            with self.assertRaisesRegex(pipeline.Rejected, "drift"):
                self.execute(self.add, self.fail)
            save.assert_not_called()
        self.client.set.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_server_failure_restores_exact_yaml_and_network(self):
        self.live.verify.side_effect = [RuntimeError("traffic failure"), None]
        with self.assertRaisesRegex(RuntimeError, "Previous YAML and network verified"):
            self.execute(self.add)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.live.data, self.before)
        self.assertEqual(self.client.set.call_count, 1)

    def test_preserve_unrelated_text_and_refuse_conflicting_ports(self):
        self.execute(self.add)
        modified = self.path.read_bytes().replace(b"allow-startup-tcp-8080", b"custom-web")
        modified = modified.replace(b"port: 8080", b"port: 8080  # web service")
        self.path.write_bytes(modified)
        self.execute("policy modify startup tcp 8080 8081")
        self.assertEqual(self.path.read_bytes(), modified.replace(b"port: 8080", b"port: 8081"))
        self.execute(self.add)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(pipeline.Rejected, "Duplicate"):
            self.execute("policy modify startup tcp 8080 8081", self.fail)
        self.assertEqual(self.path.read_bytes(), before)

    def test_external_edit_during_set_is_never_overwritten(self):
        external = self.original + b"# edited while deploying\n"

        def failed_set(*args):
            self.path.write_bytes(external)
            raise RuntimeError("deployment failed")

        self.client.set.side_effect = failed_set
        with self.assertRaisesRegex(RuntimeError, "Recovery unverified.*externally"):
            self.execute(self.add)
        self.assertEqual(self.path.read_bytes(), external)

    def test_client_verify_failure_reverses_successful_set(self):
        def read(health=False):
            if health and self.live.data != self.before:
                raise RuntimeError("client verify failed")
            return self.live.read()

        self.client.get.side_effect = read
        with self.assertRaisesRegex(RuntimeError, "Previous YAML and network verified"):
            self.execute(self.add)
        self.assertEqual(self.client.set.call_count, 2)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.live.data, self.before)

    def test_unconfirmed_recovery_never_reports_success(self):
        self.client.set.side_effect = RuntimeError("lost connection")
        self.client.get.side_effect = [self.before, self.before, RuntimeError("Get failed")]
        with self.assertRaisesRegex(RuntimeError, "Recovery unverified"):
            self.execute(self.add)
        self.assertEqual(self.path.read_bytes(), self.original)

    @unittest.skipUnless(TLS, "requires grpcio, pygnmi and openssl")
    def test_policy_cli_over_gnmi(self):
        with connect(self.target, 0) as client:
            self.client = client
            for command in ("policy add research udp 5353", "policy modify research udp 5353 5354",
                            "policy remove research udp 5354"):
                self.assertEqual(self.execute(command), 2)
                self.assertEqual(self.execute(command, self.fail), 0)
            self.assertEqual(self.path.read_bytes(), self.original)
            self.assertEqual(client.get(), self.before)


# Simulate successful and failed deployments to check what the server keeps or restores.
class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.live = FakeNetwork()
        self.before = self.live.read()
        self.want = {"hv1/bond": {"mode": "balance-tlb"}, "hv1/sw1/priority": ["ipv4-dst"]}
        self.review = pipeline.digest([self.before, self.want])
        self.target = Target(self.live, lambda: self.want)

    @patch.object(pipeline, "check", return_value=({}, {}))
    def test_unsupported_mode_shows_drift_and_blocks_apply_before_approval(self, check):
        self.live.data["hv1/bond"] = {"mode": "balance-xor"}
        client = Mock()
        client.get.side_effect = self.live.read
        for command in ("plan", "drift"):
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(pipeline.run(command, client, lambda *_: self.want), 2)
            self.assertIn("hv1/bond mode balance-xor -> balance-tlb", output.getvalue())
            self.assertIn("[BLOCKED]", output.getvalue())
            if command == "drift":
                self.assertIn("[DRIFT]", output.getvalue())
        with self.assertRaisesRegex(pipeline.Rejected, "Unsupported bond mode"):
            pipeline.run("apply", client, lambda *_: self.want, self.fail)
        client.set.assert_not_called()

    def test_direct_set_checks_all_bonds_before_any_write(self):
        # A later unsupported bond must also prevent the earlier valid changes.
        self.live.data["hv2/bond"] = {"mode": "802.3ad"}
        self.want["hv2/bond"] = {"mode": "balance-tlb"}
        before = self.live.read()
        with self.assertRaisesRegex(ValueError, "Unsupported bond mode"):
            self.target.apply(self.want, pipeline.digest([before, self.want]), lambda: True)
        self.assertEqual(self.live.writes, [])
        self.assertEqual(self.live.read(), before)
        self.live.verify.assert_not_called()

    def test_unapproved_or_stale(self):
        for changes in ({}, {"hv1/bond": self.want["hv1/bond"]}, {"unknown": True}, self.before):
            with self.assertRaises(ValueError):
                self.target.apply(changes, self.review, lambda: True)
        self.live.data["hv1/sw1/priority"] = ["changed"]
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.target.apply(self.want, self.review, lambda: True)
        self.assertEqual(self.live.writes, [])

    def test_fault_drifts_one_group(self):
        self.live.data = deepcopy(self.want)
        lab.fault(self.live, "fault remove-call-priority")
        delta = pipeline.differences(self.live.read(), self.want)
        self.assertEqual(list(delta), ["hv1/sw1/priority"])
        self.target.apply(delta, pipeline.digest([self.live.read(), self.want]), lambda: True)
        self.assertEqual(self.live.data, self.want)
        self.assertEqual(self.live.writes, ["hv1/sw1/priority"] * 2)

    def test_mid_write_failure_restores_even_partial_group(self):
        original = self.live.write

        def write(key, value):
            original(key, value)
            if len(self.live.writes) == 2:
                raise RuntimeError("partial write")
        self.live.write = write
        with self.assertRaisesRegex(RuntimeError, "restored and verified"):
            self.target.apply(self.want, self.review, lambda: True)
        self.assertEqual(self.live.data, self.before)
        self.live.verify.assert_called_once_with(self.before)

    def test_cancellation(self):
        with self.assertRaisesRegex(RuntimeError, "restored and verified"):
            self.target.apply(self.want, self.review, Mock(side_effect=[True, False]))
        self.assertEqual(self.live.data, self.before)

    def test_verify_failure_restores_drift(self):
        self.live.verify.side_effect = [RuntimeError("health"), None]
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            with self.assertRaisesRegex(RuntimeError, "restored and verified"):
                self.target.apply(self.want, self.review, lambda: True)
        self.assertIn("[ROLLBACK] Restored hv1/sw1/priority to off", output.getvalue())
        self.assertIn("[ROLLBACK] Restored hv1/bond to mode active-backup", output.getvalue())
        self.assertEqual(self.live.data, self.before)

    def test_silent_failure(self):
        self.live.write = Mock()
        with self.assertRaisesRegex(RuntimeError, "readback mismatch"):
            self.target.apply(self.want, self.review, lambda: True)

    def test_failed_rollback_blocks_writes(self):
        self.live.verify.side_effect = RuntimeError("health")
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            with self.assertRaisesRegex(RuntimeError, "unverified"):
                self.target.apply(self.want, self.review, lambda: True)
        self.assertNotIn("restored and verified", output.getvalue())
        with self.assertRaisesRegex(RuntimeError, "Writes blocked"):
            self.target.apply(self.want, self.review, lambda: True)

    @patch.object(pipeline, "check", return_value=({}, {}))
    def test_second_apply_zero_sets_and_decline(self, check):
        client = Mock()
        client.get.side_effect = lambda **kw: self.live.read()
        client.set.side_effect = lambda delta, token: self.target.apply(delta, token, lambda: True)
        with self.assertRaisesRegex(RuntimeError, "Cancelled"):
            pipeline.run("apply", client, lambda *_: self.want, lambda _: "no")
        client.set.assert_not_called()
        # The first apply changes two settings. Repeating it should change zero.
        for expected in (2, 0):
            self.assertEqual(pipeline.run("apply", client, lambda *_: self.want, lambda _: "apply"), expected)
        self.assertEqual(len(self.live.writes), 2)
        client.set.assert_called_once()

    @unittest.skipUnless(TLS, "requires grpcio, pygnmi and openssl")
    def test_mutual_tls_get_set_and_drift(self):
        import grpc
        with connect(self.target, 0) as client:
            self.assertEqual(client.get(), self.before)
            with self.assertRaises(grpc.RpcError):
                client.set(self.want, "stale")
            self.assertFalse(self.live.writes)
            client.set(self.want, self.review)
            self.assertEqual(client.get(health=True), self.want)
            self.live.data["hv1/sw1/priority"] = []
            actual = client.get()
            delta = pipeline.differences(actual, self.want)
            self.assertEqual(list(delta), ["hv1/sw1/priority"])
            client.set(delta, pipeline.digest([actual, self.want]))
            self.assertEqual(client.get(health=True), self.want)
            self.assertEqual(len(self.live.writes), 3)
            self.live.data["hv1/bond"] = {"mode": "balance-rr"}
            actual = client.get()
            self.assertEqual(actual["hv1/bond"]["mode"], "balance-rr")
            with self.assertRaises(grpc.RpcError) as error:
                client.set(pipeline.differences(actual, self.want), pipeline.digest([actual, self.want]))
            self.assertIn("Unsupported bond mode", error.exception.details())
            self.assertEqual(len(self.live.writes), 3)

    @unittest.skipUnless(TLS, "requires grpcio, pygnmi and openssl")
    @patch.object(pipeline, "check", return_value=({}, {}))
    @patch("builtins.input", return_value="test")
    def test_tls_rollback_demo_and_duplicate_paths(self, answer, check):
        import grpc
        from C4.gnmi_server import updates
        with connect(self.target, 0) as client:
            items = updates(client.pb, self.want)
            with self.assertRaises(grpc.RpcError):
                client.stub.Set(client.pb.SetRequest(update=items + items), timeout=10,
                                metadata=(("c4-plan", self.review),))
            self.assertEqual(self.live.writes, [])
            lab.rollback_test(client, self.live, lambda *_: self.want)
            self.assertEqual(client.get(), self.before)


if __name__ == "__main__":
    unittest.main()
