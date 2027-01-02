# C6 · Protect tenant identities and the management API

[Threat model](threat-model.md) · [Decision](../docs/adr/C6-01-security.md) · [Offline evidence](evidence/offline.txt)

C4 now checks that startup and research retain the tenant role and building-systems retains the building role. A swapped pair still meets the original role counts. This extra check rejects the swap before deployment and permits additional tenants. C1 and C2 validation and C3 isolation remain in place. The standalone C2 builder does not enforce the extra C4 role binding.

## Demonstrate the controls

From the **Ubuntu host terminal**, run the following in the repository root.

```bash
sudo bash C6/start.sh
```

This builds the same image as C5, runs the full security suite in a disposable container and opens the C4 Mininet console. It needs no running C5 stack. Only the Mininet stage uses a privileged container with a writable repository mount. To run just the tests and save the output in `C6/evidence/docker-*.txt`, use `sudo bash C6/start.sh --tests-only`.

If you already have a monitored lab open at `C4>`, use its existing prompt for the live checks below.

### Optional host-only checks

The following commands use the current Python environment. A host without grpcio or pygnmi skips the gNMI test. The container launcher above includes these dependencies.

```bash
python3 -B -m C6.security
python3 -B -m unittest -v C6.test_security
```

The tests exercise the C4 certificate generator and two real OpenSSL endpoints using in-memory TLS. The trusted client must finish the handshake. The client without a certificate must fail for the missing certificate reason. The separate gNMI integration test requires grpcio, pygnmi and permission to listen on loopback.

### Live checks at the C4 prompt

At the `C4>` prompt enter the following commands in order.

```text
verify
test-security
drift
exit
```

The security command exercises IPv4 and IPv6 traffic, checks that the role swap is rejected in memory, then sends a read-only Get to the lab server with the same CA trust but without a client certificate. The authenticated Get must work before and after this negative control and the configuration must remain unchanged. Inspect the session under `C4/evidence/<UTC>/session.txt`. A gRPC UNAVAILABLE alone cannot identify a TLS failure. The paired positive requests and the separate certificate-specific handshake test provide the controls.

For a tenant isolation demonstration, inspect [the existing dual-stack packet captures](../C2/evidence/isolation-bond.txt) and the C4 delivery and drop checks in the live session. Run the separate C2 topology test in a fresh course container with `python3 C2/build_network.py --test`.

## Operational limits

Certificates are short-lived and specific to one session. The management service binds to loopback. Access to the host Docker daemon, the privileged lab or its private keys is outside the protection provided by this demo. If credentials leak, end the affected session, replace the leaked credentials and inspect saved plans and logs before rebuilding from reviewed intent. Never put passwords, certificate keys or terminal login screenshots in Git.

## Rebuild the security report

Place reviewed PNG, JPEG or WebP screenshots in `C6/evidence/screenshots/`. Remove passwords or private information before including them. Run `python3 C6/make_page.py` from the repository root in a host terminal to rebuild `docs/c6/index.html`. The page includes selected checks from each saved C4 `test-security` transcript, the threat model, screenshots and offline results.

## AI use
- **Tool:** Chatgpt Gemini -- Level 3
I used AI to:
- help draft the threat model and decision record, implement the tenant-role checks, and write the security tests, Docker launcher and report generator. It also helped diagnose a certificate validation error and update the lab certificate authority’s key usage.

