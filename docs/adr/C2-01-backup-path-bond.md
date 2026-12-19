# ADR C2-01: Backup Path Uses a Linux Bond, Not Static Backup Routes (C2)

- **Date:** 2026-12-06
- **Status:** Accepted
- **Part:** C2
- **Owner:** Chiong Ke Qian

- **Updated by:** ADR C2-03 (2026-12-20): the bond stays, but its mode is now `balance-tlb`, so both uplinks carry traffic. The `primary` setting below applies to active-backup only.

## 1. What We Had to Decide and Why It Matters to Teras Hub
Each hypervisor (`hv1` on 1F, `hv2` on 2F, `hv3` in the server room) has one cable to `sw1` and one to `sw2`. Two cables are not yet a backup path: something must move the traffic when one of them dies, and it must work on both ends of a conversation. Otherwise one pulled cable cuts off a tenant or the CCTV until someone fixes it by hand, and Teras Hub's only network engineer is leaving.

## 2. Options Considered
**Option 1: Static backup routes.**
The VTEP IP sits on `lo`, each switch gets its own small subnet, and every hypervisor has a route to each other hypervisor via `sw1` (metric 10) and via `sw2` (metric 20). When a link goes down, its route is ignored and the metric 20 route takes over.

**Option 2: Linux bond, active-backup.**
Both uplinks become one `bond0` with one IP and one MAC. The link is checked every 100 ms (`miimon 100`); if the active uplink dies, traffic moves to the other one. `sw1` and `sw2` are joined by one cable, so hypervisors on different switches can still reach each other.

## 3. What We Chose and Our Evidence
We chose **Option 2: a Linux bond (active-backup) on every hypervisor**.
Both options were built from the same intent and given the same test: `st1` pings `st2` every 0.1 s for 8 s; after 2 s one cable is pulled, first `hv1`-`sw1` (sender side), then `hv2`-`sw1` (receiver side).

**Evidence (`C2/evidence/failover-bond.txt` and `C2/evidence/failover-static.txt`, produced by `bash C2/refresh.sh`):**
- Bond: 0 of 80 pings lost in both cases, still working with the cable down. One earlier run lost 1 of 80 (about 100 ms, one link-check interval).
- Static routes: 60 of 80 pings lost in both cases, broken until the cable was plugged back in.
- The same result is kept in the snapshots `C2/evidence/history/design-review/` and `C2/evidence/history/dual-stack/`.

Static routes fail because only the hypervisor that lost its cable moves to `sw2`; the other end keeps sending into the dead port. With the bond, the IP and MAC never change, so the other end does not need to know anything happened.

## 4. What It Costs and What Would Make Us Change It
**Costs.**
Only one uplink carries traffic at a time; the other waits idle. That is enough for a small building, but it is half the bandwidth that two cables could give. The `sw1`-`sw2` cable also becomes important: if it fails while hypervisors are on different switches, they cannot reach each other, so monitoring (C5) should watch it.

**What would make us change it.**
If Teras Hub needs more bandwidth between floors, we would change the bond to LACP (802.3ad) so both uplinks carry traffic, which needs switches that support it. If the building grows to many switches or several sites, we would move to a routed underlay with a routing protocol (for example BGP or OSPF with ECMP) instead of one shared layer-2 segment.