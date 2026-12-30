# C3 — Dual-Stack Access Control (Static `nftables` vs. OpenFlow 1.3)

## Task & Choice

Part C3 enforces the `C1/teras.yaml` security policies across Teras Hub's three dual-stack (IPv4 + IPv6) VXLAN tenants—**Startup** (VNI 100), **Research** (VNI 200, sharing overlapping `10.83.10.0/24` and `fd00:4883:10::/64` subnets), and **Building Systems** (VNI 999)—including the curveball **UDP 5004** video call policy over C2's `balance-tlb` + HTB QoS underlay. We implemented and benchmarked the same six policies two ways: **Static ACLs (`nftables`)** per endpoint interface, and **OpenFlow 1.3 (OVS)** per tenant bridge (`br100`, `br200`, `br999`).

| Metric (Median of 5 Rounds) | Static ACL (`nftables`) | OpenFlow 1.3 (OVS) |
| --- | --- | --- |
| Dual-Stack Security Tests | **26 / 26 PASS** | **26 / 26 PASS** |
| ACL Installation Time | 622.70 ms | 3627.76 ms (~3.63 s) |
| TCP Response Time (IPv4 / IPv6) | 1.39 ms / 1.39 ms | 4.49 ms / 4.57 ms |
| TCP Throughput (IPv4 / IPv6) | 56.85 Mbps / 57.24 Mbps | 21.19 Mbps / 22.21 Mbps |
| UDP 5004 Under Load (Loss / Max Gap / Jitter) | 0.00% / 23.16 ms / 0.53 ms | 3.00% / 41.18 ms / 1.11 ms |
| Simultaneous Upload / Uplink TX (`hv1-sw1` / `hv1-sw2`) | 123.85 Mbps (`44.82 / 43.15 MB`) | 32.01 Mbps (`11.56 / 12.34 MB`) |

- **Chosen implementation:** **OpenFlow 1.3 (OVS)** — see [ADR C3-01](docs/adr/C3-01-acl-enforcement.md) and the [C3 Report Webpage](docs/c3/index.html) for the full rationale.
- **Why:** Both modes passed **26/26** IPv4 and IPv6 security checks. Static `nftables` was faster only because it ran in the Linux kernel whereas Docker/Mininet ran OVS in userspace (`netdev`). Because Teras Hub's biggest risk is safely handing the network over when its sole engineer leaves, OpenFlow 1.3 is the better choice: its numeric priority ladder (`P300 DROP -> Building Systems` above `P200 Tenant Allow`) prevents accidental exposure of CCTV/door access, one policy per tenant bridge covers new ports automatically, and built-in per-flow counters (`ovs-ofctl dump-flows`) enable direct alerting.

---

## How to Run (C3)

Run all commands from the **repository root** inside the Mininet/Docker lab environment (prefix with `sudo` if not already running as `root`).

### 1. Validate Intent & Topology (`C1` + `C2`)

Verify `C1/teras.yaml` and `C2/topology.yaml` before building the network:

```bash
python3 C2/validate.py C2/topology.yaml
```

> **Note:** `C3/build_network.py` also runs this validation automatically and aborts if it fails.

### 2. Build Topology & Run ACL Tests (`C3/build_network.py`)

`C3/build_network.py` supports:
- `--backup {bond,static}` — underlay failover mode (default: `bond`)
- `--acl {static,openflow,none}` — ACL enforcement mode (default: `static`)
- `--no-cli` — exit automatically after running the 26 dual-stack tests instead of opening the Mininet CLI

**Run Static ACL (`nftables`) — automated:**

```bash
python3 C3/build_network.py --backup bond --acl static --no-cli
```

**Run OpenFlow 1.3 ACL (OVS) — automated:**

```bash
python3 C3/build_network.py --backup bond --acl openflow --no-cli
```

**Run without ACLs (baseline connectivity check):**

```bash
python3 C3/build_network.py --backup bond --acl none
```

**Interactive Mode (inspect topology & rules in Mininet CLI):**
Omit `--no-cli` to stay in the `mininet>` prompt after tests finish:

```bash
python3 C3/build_network.py --backup bond --acl openflow
```

### 3. Generate the C3 Report Webpage (`docs/c3/index.html`)

**Collect NEW evidence (5 alternating rounds) and rebuild the page:**
Runs both `static` and `openflow` 5 times, archives any previous evidence into a `.zip` in `C3/evidence/`, writes `C3/evidence/acl_evidence.json` + raw `.log` files, and generates `docs/c3/index.html`:

```bash
python3 C3/make_page.py --run
```

**Rebuild the page from EXISTING evidence (fast, no Mininet run):**

```bash
python3 C3/make_page.py
```

**Rebuild from specific log or JSON files:**

```bash
python3 C3/make_page.py --run
```

## AI Use

- **Tool used:** Google Gemini.
- **What it did:**
  - Helped explain the C3 task requirements, dual-stack ACL concepts, and curveball implications.
  - Prepared and refined code (`C3/acl_tests.py`, `C3/make_page.py`, and ACL rule logic) based on my explanations, design intent, and debugging outputs from the Docker/Mininet environment.
  - Assisted with drafting and editing the text for ADR `C3-01`, the one-page C3 report, and this README.
- **Ownership & verification:** All engineering decisions (including choosing OpenFlow 1.3 over static `nftables`) are my own and rest on our measured evidence. Every benchmark result, test log (`C3/evidence/acl_evidence.json`), and webpage screenshot comes directly from our own Mininet/Docker network, and I can explain all submitted code and configurations.
