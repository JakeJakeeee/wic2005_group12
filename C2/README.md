# C2: Underlay and tenants

Owner: CHIONG KE QIAN -- kqkq2004

An emulated building network for Teras Hub with a backup path, and three tenants each in their own dual-stack (IPv4 + IPv6) VXLAN overlay. startup and research use the same IPv4 and IPv6 addresses on purpose; building-systems must never be reachable from a tenant.

## What is built

- Underlay `10.83.0.0/24`, MTU 9000, two switches (sw1, sw2) joined by one cable.
- Three hypervisors (hv1 1F, hv2 2F, hv3 server room). Each is a VTEP and has one uplink to each switch.
- Backup path and load sharing: each hypervisor's two uplinks form one Linux bond (`bond0`, balance-tlb, ADR C2-03). Different flows are sent on different uplinks, so several uploads use both. The link is checked every 100 ms; if one uplink dies, the other carries everything, and both send again once it is repaired.
- Uplink speed and call priority: each uplink is limited to 100 Mbit/s (`uplink-mbps`). On every uplink a `tc htb` scheduler sends the start-up's video calls (UDP 5004, listed in `priority-traffic`) before other traffic.
- One Linux bridge and one VXLAN device per tenant on every hypervisor that hosts it: startup VNI 100, research VNI 200, building-systems VNI 999.
- Endpoints: st1, st2 (startup), rs1, rs2 (research, same IPv4 and IPv6 addresses as startup), cam1, cctv1 (building-systems).
- Dual-stack overlay: every endpoint has an IPv4 and an IPv6 address from its tenant's subnets in C1 (`fd00:4883:10::/64` for startup and research, `fd00:4883:99::/64` for building-systems). The underlay stays IPv4: VXLAN carries the IPv6 frames inside IPv4 UDP, so the hypervisors and switches need no IPv6. IPv6 is switched on for every endpoint when the network is built, so it works in the Mininet CLI, the demos and the failover tests, not only in the isolation tests.

## How it is built

- `C1/teras.yaml` says what Teras Hub wants: tenants, VNIs, subnets, policies.
- `C2/topology.yaml` says how it is wired: switches, hypervisors, uplinks, MTU, which endpoint sits on which hypervisor.
- `C2/c2-topology.yang` holds the rules for `topology.yaml`, for example MTU at least 1550, two uplinks per hypervisor, every endpoint's tenant must exist in C1, and every endpoint has an IPv6 inside `fd00:4883::/32` that no other endpoint in the same tenant uses. For the curveball it also requires `bond-mode: balance-tlb` (so neither `active-backup` nor a missing bond-mode can leave an uplink idle again) and the start-up's UDP 5004 in `priority-traffic`.
- `C2/validate.py` is the gate: it runs C1's check first, then checks both files together, then checks that every IPv4 and IPv6 address is inside its tenant's subnet. If any check fails, nothing is built.
- `C2/build_network.py` builds the network in Mininet only after the gate passes.

## How to run it

All commands run from the repo root, inside the course container.

- Everything at once: `bash C2/refresh.sh` reruns every test, saves the results in `C2/evidence`, and regenerates the page.
- Only the topology rules: `bash C2/run_tests.sh`
- Build and test isolation: `python3 C2/build_network.py --test`
- Pull a cable and measure: `python3 C2/build_network.py --failover`
- The option we compared against: `python3 C2/build_network.py --backup static --failover`
- Exit codes: 0 = passed, 1 = rejected by a rule or a test failed, 2 = the check could not run (for example yanglint missing, or a ping or capture that gave no result). A 2 means fix the environment, not the topology.

## Evidence (in C2/evidence)

- `validation-tests.txt`: the good topology passes and 19 bad ones are each rejected for their own reason, 3 of them for IPv6 and 5 for the curveball (21 passed) and 1 for an uplink speed below 2.
- `gate.txt`: two wrong topologies are stopped by the gate and nothing is built.
- `isolation-bond.txt`: 16 isolation tests pass: T1-T9 over IPv4, and T10-T16 the same checks over IPv6. The same IPv4 10.83.10.2 and the same IPv6 fd00:4883:10::2 reach st2 only, never rs2; a tenant with a faked building IPv4 or IPv6 still cannot reach cam1 or cctv1.
- `vxlan-demo.txt`: switching hv1's VTEP off cuts st1 from st2, while research keeps working.
- `failover-bond.txt` and `failover-static.txt`: one cable pulled on each side. The bond lost at most 1 of 80 pings (about 100 ms, its link check interval); static routes lost every ping until the cable was repaired. With balance-tlb, after each repair 64 small flows must also be answered, so both uplinks really work again.
- `mtu-bond.txt`: with the switch ports at 1500, small pings still work but full-size packets are silently dropped (MTU black hole).
- `isolation.txt` and `mtu.txt`: the same tests on the first build with one switch, kept as history.
- `history/`: snapshots kept with `--keep`: `design-review` (IPv4 only), `dual-stack` (after IPv6 was added), `before-curveball` (100 Mbit/s uplinks, still active-backup) and `after-curveball` (balance-tlb and call priority).
- `curveball-check-catches-active-backup.txt`: `bond-mode` set back to `active-backup` is rejected and nothing is built (curveball Step 5).
- `failover-check-catches-primary.txt`: the old bond `primary` setting is put back for one run (`C2/tests/demo_primary_bug.py`); after a cable repair only 27/64 flows are answered and `--failover` fails.
- Curveball before/after measurements: `curveball/evidence/baseline/`, `curveball/evidence/improved/`, and `curveball/evidence/improved-primary-bug/` (the run that showed the bond lost its load sharing after a cable repair). The numbers are in ADR C2-03.

## Decisions

- `docs/adr/C2-01-backup-path-bond.md`: why the backup path uses a bond, not static routes.
- `docs/adr/C2-02-underlay-mtu.md`: why the underlay MTU is 9000 and anything below 1550 is rejected.
- `docs/adr/C2-03-two-uplinks-share-load.md`: curveball. Why both uplinks now carry uploads (balance-tlb) and calls go first (tc priority).

## Curveball: two uplinks, one busy

The start-up wanted faster uploads without choppy calls, even when a link fails. Each hypervisor had two uplinks, but the bond was active-backup, so the second one only waited for a failure.

1. **Cause, with evidence:** with eight uploads the backup uplink sent 0% of the bytes, and eight uploads were no faster than one (`curveball/evidence/baseline/`).
2. **Options compared:** LACP, balance-xor, balance-tlb only, balance-tlb with call priority ([ADR C2-03](../docs/adr/C2-03-two-uplinks-share-load.md)).
3. **Fix, written in the intent:** `bond-mode: balance-tlb` and `priority-traffic` for the start-up's UDP 5004 in `topology.yaml`. C3 and the experiment use the same plan, so nothing was copied by hand.
4. **Nothing else broke:** 21/21 rules, 16/16 isolation, at most 1/80 pings lost on a cable cut (`evidence/`). Eight uploads went from 91 to 178 Mbit/s, call jitter roughly halved, and cutting the call's own uplink now interrupts it for about 20 ms instead of 53 to 111 ms (`curveball/evidence/improved/20261220-200137-118708Z/`).
5. **Automatic check:** YANG rejects `active-backup` or a missing `bond-mode`, and nothing is built (`evidence/curveball-check-catches-active-backup.txt`).

### Reflection

**What was wrong in our design.** ADR C2-01 treated the second uplink only as a backup (active-backup), so half of the capacity the start-up pays for sat idle, and the design had no way to protect calls when an uplink is full. We also set a bond `primary` that only fits active-backup. **What we changed:** balance-tlb with call priority, written in the intent; a primary only for active-backup; and checks in YANG and the failover test so the idle-uplink design cannot come back.

**The problem was invisible until we modelled the real constraint.** With Mininet's default 10 Gbit/s links nothing ever filled up, so a second uplink could not show any gain. Limiting each uplink to 100 Mbit/s made the idle link measurable. A test only proves a fix if it recreates the limit the users hit.

**Our own tests caught a defect in the fix.** The `primary` setting came from ADR C2-01, where it was right for active-backup. In balance-tlb it made the bond move back to `sw1` after a repair, and afterwards many flows no longer got through even though both uplinks still sent, so the speed-up was lost after the first cable cut. Our own `--failover` test still passed, because it only checked that pings get through. I then extended it: after each repair it sends 64 small flows and needs them answered. With the old setting put back it now fails (27/64), and without it it passes (64/64). My first version only counted packets sent and still missed the bug, because a flow can be sent and never arrive. I learned two things: test the recovery, not only the failure; and when a mode changes, recheck every setting that the old mode needed.

**Not every number improved, and we said so.** Call loss stayed at about 0.6 to 1.1% while uploads run, before and after the fix. Instead of hiding it, we checked what we could: a call with no uploads lost nothing, so the loss comes with load; the uplinks report `TX dropped 0` and the call is already in the priority class, so it does not come from the uplink queue. We did not measure where it does come from; our best explanation is CPU contention in the emulator, where every host, switch and OVS bridge shares a few laptop cores under load.

**What we would do differently.** Measure a call with no uploads, as a control, from the start. It was added to the experiment later; it showed the loss only appears under load, which we could have known on the first day. We would also record where packets are dropped, so the cause of the call loss is measured rather than inferred.

**The cost of the check.** Because YANG now rejects `active-backup`, the baseline cannot be rerun on `main`; it needs commit `c7d03ea`. We accepted this, because a check that can be switched off would not stop the problem coming back.

## AI use
- **Tool:** Claude AI -- Level 3
I used AI to:
- **Explain concepts:** bonding modes, `tc htb` and VXLAN header offsets, with step-by-step instructions.
- **Suggest code:** drafts of the YANG `must` rules for the curveball check, the new invalid test topologies in `C2/tests/make_bad_tests.py`, the bond and `tc` changes and the load-sharing check in `C2/build_network.py`, `C2/tests/demo_primary_bug.py`, and small changes to `C2/refresh.sh` and `C2/make_page.py`.
- **Debug:** read error output and test results to find causes, for example the `primary` setting that stopped load sharing after a cable repair.

## Web page

- `docs/c2/index.html`, generated by `C2/make_page.py` from the intent and the evidence. It shows the topology, the results and every evidence file.
