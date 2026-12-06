C2-02: Underlay MTU is 9000, and the schema rejects anything below 1550


1. What did we have to decide, and why does it matter to Teras Hub?

Tenant devices send normal 1500-byte packets. VXLAN wraps each one in 50 more bytes of headers, so the underlay must carry 1550-byte packets. If it cannot, small packets still work but full-size ones are dropped without any error (an MTU black hole): ping looks fine while file transfers and web pages hang. This is very hard for the next engineer to find, so we must stop it by design.



2. Which options did we consider?

- Keep the underlay at 1500 and lower every tenant device to 1450.
- Raise the underlay to 9000 (jumbo frames) and keep tenants at 1500.
- Also: let packets be fragmented. Rejected, because switches drop oversized frames instead of fragmenting them.



3. What did we choose, and what's our evidence?

Underlay MTU 9000, with a YANG rule `range "1550..9216"` in `C2/c2-topology.yang`'s schema so a smaller value is rejected before anything is built.

- With 9000, a full-size 1500-byte ping with "do not fragment" works. When we lowered only the switch ports to 1500, small pings still worked but the full-size ping lost 100%; back to 9000, it worked again (`C2/evidence/mtu-bond.txt`).
- A topology with MTU 1500 is rejected by the gate and nothing is built (`C2/evidence/gate.txt`, `C2/evidence/validation-tests.txt`).

We kept tenants at 1500 because tenants plug in their own laptops and devices, which all default to 1500; we cannot change every one of them.



4. What does it cost?

- Every underlay port (hypervisors and switches) must be set to 9000. The schema checks the intent, but a port changed by hand later is not caught.