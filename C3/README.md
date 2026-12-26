## C3 — Dual-Stack Access Control (Task & Choice)

Part C3 enforces the `C1/teras.yaml` security policies across Teras Hub's three dual-stack VXLAN tenants (`startup`, `research`, and `building-systems`), including overlapping IPv4/IPv6 subnets between Startup and Research and the curveball UDP 5004 video call policy over C2's `balance-tlb` + HTB QoS underlay. We implemented and benchmarked the same policies two ways: **Static ACLs (`nftables`)** per interface and **OpenFlow 1.3 (OVS)** per tenant bridge.

- **Our choice:** **OpenFlow 1.3 (OVS)**.
- **Why:** Both modes passed **26/26** IPv4 and IPv6 security checks across 5 benchmark rounds. Although static `nftables` was faster in our lab (kernel datapath vs. userspace `netdev` OVS), Teras Hub's main risk is safe handover when its sole engineer leaves. OpenFlow's numeric priority ladder (`P300 DROP -> Building Systems` above `P200 Tenant Allow`) prevents accidental exposure of CCTV/door access, centralizes rules per tenant bridge, and provides built-in flow counters (`ovs-ofctl dump-flows`) for alerting.

## AI Use

- **Tool used:** Google Gemini.
- **What it did:**
  - Helped explain the C3 task requirements, dual-stack ACL concepts, and curveball implications.
  - Prepared and refined code (`C3/acl_tests.py`, `C3/make_page.py`, and ACL rule logic) based on my explanations, design intent, and debugging outputs from the Docker/Mininet environment.
  - Assisted with drafting and editing the text for ADR `C3-01`, the one-page C3 report, and this README section.
- **Ownership & verification:** All engineering decisions (including choosing OpenFlow 1.3 over static `nftables`) are my own and rest on our measured evidence. Every benchmark result, test log (`C3/evidence/acl_evidence.json`), and webpage screenshot comes directly from our own Mininet/Docker network, and I can explain all submitted code and configurations.
