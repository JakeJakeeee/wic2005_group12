"""Run offline role and TLS controls and, where installed, the actual gNMI service."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import shutil
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch

from C2.validate import INTENT_FILE, load_yaml
from C4 import gnmi_server, pipeline
from C6 import security


def handshake(directory, authenticated):
    """Use two OpenSSL memory streams so the control needs no ports or Mininet."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(directory / "server.crt", directory / "server.key")
    server.load_verify_locations(cafile=directory / "ca.crt")
    server.verify_mode = ssl.CERT_REQUIRED
    client = ssl.create_default_context(cafile=directory / "ca.crt")
    if authenticated:
        client.load_cert_chain(directory / "client.crt", directory / "client.key")
    ci, co, si, so = (ssl.MemoryBIO() for _ in range(4))
    c = client.wrap_bio(ci, co, server_hostname="127.0.0.1")
    s = server.wrap_bio(si, so, server_side=True)
    for _ in range(20):
        done = 0
        for side, outgoing, incoming in [(c, co, si), (s, so, ci)]:
            try:
                side.do_handshake()
                done += 1
            except ssl.SSLWantReadError:
                pass
            incoming.write(outgoing.read())
        if done == 2:
            return s.getpeercert()
    raise AssertionError("TLS handshake did not finish")


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.intent = load_yaml(INTENT_FILE)

    def test_role_swap_rejected_without_editing_file(self):
        original = deepcopy(self.intent)
        pipeline.check_policies(self.intent)
        security.reject_role_swap(self.intent)
        self.assertEqual(self.intent, original)

    def test_missing_or_duplicate_role_rejected(self):
        for tenants in (self.intent["tenant"][:2], self.intent["tenant"] * 2):
            with self.assertRaisesRegex(pipeline.Rejected, "Required tenant"):
                pipeline.check_policies({**self.intent, "tenant": tenants})

    def test_extra_tenant_allowed(self):
        self.intent["tenant"].append({"name": "extra", "role": "tenant"})
        security.check_roles(self.intent)

    def test_cross_tenant_permit_rejected(self):
        self.intent["policy"].append(dict(self.intent["policy"][0], name="extra",
                                          **{"dest-tenant": "building-systems"}))
        with self.assertRaisesRegex(pipeline.Rejected, "same-tenant"):
            pipeline.check_policies(self.intent)

    @unittest.skipUnless(shutil.which("openssl"), "openssl required")
    def test_certificate_required_real_tls_in_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            gnmi_server.certificates(directory)
            self.assertIn("client", str(handshake(directory, True)["subject"]))
            with self.assertRaises(ssl.SSLError) as failure:
                handshake(directory, False)
            self.assertEqual(failure.exception.reason, "PEER_DID_NOT_RETURN_A_CERTIFICATE")
            print("[PASS] Trusted client accepted. Missing certificate rejected by TLS server.")

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("grpc", "pygnmi"))
                         and shutil.which("openssl"), "gRPC, pygnmi and openssl required")
    def test_certificate_free_get_against_c4(self):
        network = Mock()
        network.read.return_value = {"hv1/hv1-sw1/priority": []}
        target = gnmi_server.Target(network, network.read)
        with patch.object(pipeline, "check", return_value=(self.intent, {})), \
                gnmi_server.connect(target, 0) as client:
            security.demonstrate(client, lambda *_: network.read())
        network.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
