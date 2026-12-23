"""Exercise the real C4 transaction service against an in-memory network."""
from copy import deepcopy
import io
import json
import os
import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import yaml
from C4.gnmi_server import Target
from C5.monitor import Guard, FILTERS, metrics, counters, handler, running

PATH = "hv1/hv1-sw1/priority"
OTHER = "hv1/hv1-sw2/priority"
ACL = "hv1/hv1-br100/acl"


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.desired = {PATH: FILTERS, OTHER: FILTERS, ACL: ["protected"]}
        self.live = deepcopy(self.desired)
        self.network = Mock()
        self.network.read.side_effect = lambda: deepcopy(self.live)
        self.network.write.side_effect = self.live.__setitem__
        self.target = Target(self.network, lambda: deepcopy(self.desired))
        self.client = Mock()
        self.client.get.side_effect = lambda **kwargs: self.network.read()
        self.client.set.side_effect = lambda diff, token: self.target.apply(diff, token, lambda: True)
        self.now = 0
        self.guard = Guard(self.client, self.target.desired, {PATH, OTHER}, lambda: self.now)

    def three(self):
        return [self.guard.poll() for _ in range(3)]

    def test_single_missing_priority_auto_repair_and_idempotency(self):
        self.live[PATH] = []
        self.assertEqual(self.three(), ["pending", "pending", "repaired"])
        self.assertEqual(self.three(), ["healthy"] * 3)
        self.network.write.assert_called_once_with(PATH, FILTERS)
        self.network.verify.assert_called_once_with(self.desired)
        self.assertIn(unittest.mock.call(health=True), self.client.get.call_args_list)
        self.assertEqual(self.guard.repairs, 1)

    def test_unrelated_partial_and_multiple_changes_need_operator(self):
        for change in ({ACL: []}, {PATH: ["ipv4-src"]}, {PATH: [], OTHER: []}, {PATH: [], ACL: []}):
            self.live = {**self.desired, **change}
            self.assertEqual(self.three(), ["manual"] * 3)
        self.client.set.assert_not_called()

    def test_observation_must_be_consecutive_and_identical(self):
        self.live[PATH] = []
        self.guard.poll()
        self.guard.poll()
        self.live = {**self.desired, OTHER: []}
        self.assertEqual(self.guard.poll(), "pending")
        self.assertEqual(self.guard.count, 1)
        self.live = deepcopy(self.desired)
        self.assertEqual(self.guard.poll(), "healthy")
        self.client.set.assert_not_called()

    def test_invalid_intent_resets_confirmation(self):
        self.live[PATH] = []
        self.guard.poll()
        self.guard.poll()
        self.guard.desired = Mock(side_effect=ValueError("bad intent"))
        with self.assertRaises(ValueError):
            self.guard.poll()
        self.assertEqual(self.guard.count, 0)
        self.client.set.assert_not_called()

    def test_cooldown_and_latched_limit(self):
        self.live[PATH] = []
        self.three()
        self.live[PATH] = []
        self.now = 59
        self.assertEqual(self.three()[-1], "cooldown")
        self.now = 60
        self.assertEqual(self.guard.poll(), "repaired")
        self.now = 120
        self.live[PATH] = []
        self.three()
        self.live[PATH] = []
        self.now = 180
        self.assertEqual(self.three()[-1], "disabled")
        self.now = 999
        self.assertEqual(self.guard.poll(), "disabled")
        self.assertEqual(self.client.set.call_count, 3)

    def test_attempts_age_out(self):
        for self.now in (0, 60, 120, 600):
            self.live[PATH] = []
            self.assertEqual(self.three()[-1], "repaired")

    def test_stale_review_cancelled_before_write(self):
        self.live[PATH] = []
        def concurrent(diff, token):
            self.live[ACL] = []
            self.target.apply(diff, token, lambda: True)
        self.client.set.side_effect = concurrent
        with self.assertRaisesRegex(ValueError, "Stale plan"):
            self.three()
        self.network.write.assert_not_called()
        self.assertTrue(self.guard.disabled)

    def test_failed_traffic_check_rolls_back_and_latches(self):
        self.live[PATH] = []
        self.network.verify.side_effect = [RuntimeError("bad delivery"), None]
        with self.assertRaisesRegex(RuntimeError, "restored and verified"):
            self.three()
        self.assertEqual(self.live[PATH], [])
        self.assertEqual(self.guard.repairs, 0)
        self.assertEqual(self.three(), ["disabled"] * 3)
        self.client.set.assert_called_once()


class ExportTests(unittest.TestCase):
    def test_export_fields_and_failure(self):
        source = Mock()
        source.read_text.return_value = "hv1-sw1: " + " ".join(map(str, range(16)))
        status = Guard(None, None, set()).status()
        def body():
            return metrics({"hv1": (source, ["hv1-sw1"])}, status).decode()
        self.assertIn('teras_uplink_rx_bytes_total{hv="hv1",port="hv1-sw1"} 0\n', body())
        self.assertIn('teras_uplink_tx_bytes_total{hv="hv1",port="hv1-sw1"} 8\n', body())
        self.assertIn('teras_uplink_tx_dropped_total{hv="hv1",port="hv1-sw1"} 11\n', body())
        source.read_text.return_value = ""
        self.assertIn('teras_collector_ok{hv="hv1"} 0', body())
        self.assertNotIn('tx_bytes_total{', body())

    @unittest.skipUnless(Path("/proc/self/net/dev").exists(), "Linux procfs")
    def test_real_linux_loopback_counter(self):
        rx, tx, drops = counters(Path("/proc/self/net/dev").read_text(), ["lo"])["lo"]
        self.assertGreaterEqual(min(rx, tx, drops), 0)

    def test_read_only_http_endpoint(self):
        collect = Mock(return_value=b"teras_repairs_total 1\n")
        for method, url, expected in (("GET", "/metrics", b"200 OK"),
                                       ("GET", "/", b"404"), ("POST", "/metrics", b"501")):
            request = Mock()
            request.makefile.return_value = io.BytesIO(f"{method} {url} HTTP/1.0\r\n\r\n".encode())
            handler(collect)(request, ("127.0.0.1", 1), Mock())
            response = b"".join(c.args[0] for c in request.sendall.call_args_list)
            self.assertIn(expected, response)
            if expected == b"200 OK":
                self.assertTrue(response.endswith(collect.return_value))
                self.assertIn(b"text/plain; version=0.0.4", response)
        collect.assert_called_once()

    def test_background_poll_repair_and_stop(self):
        network = Mock()
        network.ports = {"hv1": ["hv1-sw1"]}
        network.net.get.return_value.pid = os.getpid()
        client = Mock()
        live = {PATH: []}
        client.get.side_effect = lambda **kwargs: deepcopy(live)
        client.set.side_effect = lambda diff, token: live.update(diff)
        with tempfile.TemporaryDirectory() as tmp, patch("C5.monitor.INTERVAL", 0.01), \
                patch("C5.monitor.ThreadingHTTPServer") as http:
            with running(network, client, lambda: {PATH: FILTERS}, threading.Lock(), Path(tmp)) as status:
                deadline = time.monotonic() + 2
                while not status()["repairs"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(status()["repairs"], 1)
            http.return_value.__enter__.return_value.shutdown.assert_called_once()
            records = (Path(tmp) / "monitor.jsonl").read_text().splitlines()
            self.assertEqual([json.loads(line)["state"] for line in records[:3]],
                             ["pending", "pending", "repaired"])
            client.set.assert_called_once()

    def test_dashboard_provisioning(self):
        root = Path("C5/grafana")
        ds = yaml.safe_load((root / "provisioning/datasources/teras.yaml").read_text())
        dashboard = json.loads((root / "dashboards/overview.json").read_text())
        for panel in dashboard["panels"]:
            self.assertEqual(panel["datasource"]["uid"], ds["datasources"][0]["uid"])
        self.assertEqual(len(dashboard["panels"]), 10)


if __name__ == "__main__":
    unittest.main()
