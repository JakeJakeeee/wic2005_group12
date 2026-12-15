# ADR C2-02: Underlay MTU Is 9000, and the Schema Rejects Anything Below 1550 (C2)

- **Date:** 2026-12-06
- **Status:** Accepted
- **Part:** C2
- **Owner:** Chiong Ke Qian

## 1. What We Had to Decide and Why It Matters to Teras Hub
Tenant devices send normal 1500-byte packets. VXLAN wraps each one in 50 more bytes of headers, so the underlay must carry 1550-byte packets. If it cannot, small packets still work but full-size ones are dropped without any error (an MTU black hole): ping looks fine while file transfers and web pages hang. This is very hard for the next engineer to find, so we must prevent it by design.

## 2. Options Considered
**Option 1: Keep the underlay at 1500 and lower every tenant device to 1450.**
No change to the switches, but every tenant laptop, camera and server would need its MTU lowered by hand, and one device left at 1500 brings the black hole back.

**Option 2: Raise the underlay to 9000 (jumbo frames) and keep tenants at 1500.**
Only our own equipment changes. Tenants keep the default that every device already uses.

**Option 3: Let oversized packets be fragmented.**
Rejected: switches drop frames that are too big instead of fragmenting them, so this does not work at layer 2.

## 3. What We Chose and Our Evidence
We chose **Option 2: underlay MTU 9000, with tenants at 1500**, plus a YANG rule `range "1550..9216"` in `C2/c2-topology.yang` so a smaller underlay MTU is rejected before anything is built.

**Evidence (`C2/evidence/mtu-bond.txt`, `C2/evidence/gate.txt` and `C2/evidence/validation-tests.txt`, produced by `bash C2/refresh.sh`):**
- With 9000, a full-size 1500-byte ping with "do not fragment" works.
- With only the switch ports lowered to 1500, small pings still work but the full-size ping loses 100%; back at 9000 it works again (4 work, 1 black-holed).
- A topology with MTU 1500 (`C2/tests/bad-low-mtu.yaml`) is rejected by the schema, and the gate stops the build: nothing is built.
- IPv6 tenant traffic also fits: tenants still send at most 1500 bytes, so the same 1550 minimum applies (see C2-03).

## 4. What It Costs and What Would Make Us Change It
**Costs.**
Every underlay port, on the hypervisors and the switches, must be set to 9000. The schema checks the intent, but a port changed by hand later is not caught, so the MTU demo (`C2/demo_mtu.cli`) should be rerun after any hardware change.

**What would make us change it.**
If Teras Hub buys switches that do not support jumbo frames, we would go back to Option 1 and set the tenant MTU to 1450 from the intent, so it is applied automatically instead of by hand. If the underlay ever runs over IPv6, the VXLAN overhead grows to 70 bytes and the minimum in the schema would have to rise to 1570.