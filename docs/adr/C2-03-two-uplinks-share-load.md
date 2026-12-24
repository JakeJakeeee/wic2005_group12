# ADR C2-03: Both Uplinks Carry Uploads, and Calls Go First (C2)

- **Date:** 2026-12-19 (accepted 2026-12-20, results updated 2026-12-22)
- **Status:** Accepted
- **Part:** C2
- **Owner:** Chiong Ke Qian
- **Updates:** ADR C2-01 (the bond stays; only its mode changes)

## 1. What We Had to Decide and Why It Matters to Teras Hub
The start-up uploads large files while its staff are on video calls. Every hypervisor has two uplinks, but ADR C2-01 put them in an active-backup bond, so only the link to `sw1` carries traffic and the link to `sw2` waits for a failure. The start-up wants faster uploads, without breaking calls, and it must still work when one link fails.

Jiaming's measurement (`curveball/evidence/before/`) shows the cause. With one upload and with eight uploads at the same time, the backup link sent **0%** of the bytes. It only worked during a cable cut (about 31% of a 30-second test), and traffic went back to `sw1` as soon as the cable was repaired.

Those uplinks were 10 Gbit/s, but the laptop could only push about 466 Mbit/s, so a link never filled up. Using a second link could not show any speed-up, and a call would never get squeezed. To model a real, slower uplink, we first set `uplink-mbps: 100` in `C2/topology.yaml`. With the bond still active-backup, one upload then reached **95.6 Mbit/s**: the whole site is held to one 100 Mbit/s link.

## 2. Options Considered
**Option 1: LACP (802.3ad).**
Both links form one logical link that the switch also knows about, and both carry traffic. This is what ADR C2-01 suggested for "more bandwidth". But LACP needs both links to end on the same switch, or on two switches that act as one (MLAG). Our hypervisors connect to two separate switches, so the bond would never come up as one link.

**Option 2: Bond mode `balance-xor`.**
Each flow is sent on one link, chosen by a hash of its addresses and ports, so different uploads use different links. But both links send with the same MAC address. Because `sw1` and `sw2` are joined by a cable, each switch keeps relearning where the hypervisor is (MAC flapping). `balance-xor` is meant for links that go to one switch set up as a static link group.

**Option 3: Bond mode `balance-tlb` only.**
Outgoing flows are spread over both links by the same kind of hash (`tlb_dynamic_lb 0`, `xmit_hash_policy layer3+4`). Each link sends with its own MAC, so the switches need no setup and do not see one MAC in two places. If a link fails (`miimon 100`), the other carries everything. Uploads get faster, but calls and uploads still share the same queue on each link. When the uploads fill a link, a call on that link waits behind them.

**Option 4: `balance-tlb` plus priority for calls.**
Option 3, and on every uplink a small `tc` scheduler (`htb`): the link is limited to `uplink-mbps`, and traffic listed under `priority-traffic` (the start-up's UDP 5004) is sent first. On the uplink the call is inside VXLAN, so the filter looks past the outer headers to find the inner port. It also checks the VNI, so only the start-up tenant's calls are given priority.

We did not consider fixes the brief rules out: leaving the bond as it is, a one-off manual `tc` command, or asking staff not to upload during calls.

## 3. What We Chose and Our Evidence
We chose **Option 4: `balance-tlb` with priority for the start-up's calls**. Options 1 and 2 do not fit two separate switches. Option 3 makes uploads faster but leaves calls to compete with them, and calls are half of what the start-up asked for.

Everything is written in `C2/topology.yaml` and checked by `C2/c2-topology.yang` before anything is built:
- `uplink-mbps`: the speed of each uplink (2 to 100000; 0 and 1 are rejected, because the priority class keeps 1 Mbit/s).
- `bond-mode: balance-tlb`. The model now **rejects** `active-backup`, and a missing `bond-mode` too, because its default is `active-backup`.
- `priority-traffic`: the start-up's UDP 5004 must be listed, the tenant must exist in C1, and it needs `uplink-mbps`.

`C2/build_network.py` turns these into `ip link` and `tc` commands in `underlay_commands`. C3's network builder calls the same function, so C3 gets the same bond and the same limits without its own copy.

**Tests after the change:** validation 20/20 (5 new bad files for this ADR), isolation 16/16, cable cuts F1 1/80 and F2 0/80 lost, both "survives: YES, after repair: OK". At most one 100 ms probe is lost, which is the bond's detection time (`miimon 100`).

**Before and after** (`curveball/experiment.py`, three rounds each, same 100 Mbit/s limit, medians unless a range is given). In the cable cut test, the experiment finds the uplink that carries the call and cuts that one, at 10 s, and repairs it at 20 s.

| Measurement | Before: `active-backup` | After: `balance-tlb` + call priority |
|---|---|---|
| One upload (Mbit/s) | 88.68 | 88.79 |
| Eight uploads (Mbit/s) | 91.00 | **177.73** |
| Second uplink's share of bytes, eight uploads | 0% | **44.1 to 50.3%** |
| Call mean jitter during eight uploads | 0.80 to 0.82 ms | **0.42 to 0.45 ms** |
| Call loss during eight uploads | 0.57 to 1.14% | 0.76 to 1.14% |
| Call alone, no uploads: loss / longest gap | 0 of 1050 / 21 to 23 ms | 0 of 1050 / 21 to 23 ms |
| Eight uploads, the call's uplink cut: sender Mbit/s before / during / after | about 92 / 90 / 91 | about **180 / 91 / 177** |
| Call gap across the cut | 53 to 111 ms | **19 to 21 ms** |

Evidence: `curveball/evidence/baseline/20261220-195057-324645Z/` and `curveball/evidence/improved/20261220-200137-118708Z/` (see `07-summary.txt` in each). Our earlier runs (`baseline/20261219-201559-957290Z/` and `improved/20261219-211151-796824Z/`) show the same pattern: eight uploads went from 91 to 180 Mbit/s.

What this shows:
- **Eight uploads nearly doubled** (91 to 178 Mbit/s), and the second uplink went from idle to about half of the bytes.
- **One upload did not change**, as expected: one flow always uses one link.
- **Calls are smoother**: mean jitter during uploads roughly halved. The call packets go into the priority class (`02-bonding-qos.txt`: class 1:10 counts packets on the uplink the call uses).
- **Cutting the call's own uplink barely interrupts it**: the gap across the cut fell from 53 to 111 ms to about 20 ms, which is one call packet interval. We measured this but did not investigate why it is so much shorter than with active-backup.
- **A cable cut no longer costs the speed-up for good**: throughput drops to one link during the cut and returns to about 177 Mbit/s when the cable is back. The experiment also checks that all 8 uploads keep making progress after the repair and that both uplinks send again.

**One honest limit in these numbers: call loss did not improve.** About 0.6 to 1.1% of call packets are lost while uploads run, before and after the fix. With no uploads, the call loses nothing (0 of 1050, in both modes), so the loss comes with load. But it does not come from the uplink queue: the uplinks report `TX dropped 0` (`05-multiple-uploads.txt`), and the call is already in the priority class (`02-bonding-qos.txt`). We did not measure where it does come from; our best explanation is CPU contention in the emulator, where every host, switch and OVS bridge (userspace `netdev` datapath) shares the same few CPU cores of one laptop under WSL. We did not fix this; it is a limit of the lab, not of the design.

**A bug the verification found.** Our first full "after" run lost the load sharing after a cable repair: before the cut 182 Mbit/s, after the repair only 91, and later rounds stayed at 91 (`curveball/evidence/improved-primary-bug/`). The cause was the `primary hv1-sw1` setting that ADR C2-01 added for active-backup. With balance-tlb and a primary, the bond moves back to `sw1` after the repair, and afterwards many flows no longer get through, even though both uplinks still send. Their TCP connections stall, so only the flows on one uplink carry the upload. We did not trace the exact cause inside the kernel; we confirmed it by testing with and without the setting. `C2/build_network.py` now sets a primary only for `active-backup`, and the next run returns to about 180 Mbit/s after every repair.

C2's own `--failover` test now checks this as well: after each repair it sends 64 small flows to an echo on the other start-up endpoint and needs at least 90% of them answered. With the old primary put back for one run (`C2/tests/demo_primary_bug.py`), only 27 of 64 flows were answered and the test failed (`C2/evidence/failover-check-catches-primary.txt`); without it, 64 of 64. A first version that only counted packets sent did not catch the bug, because a flow can be sent and still never arrive.

**The automatic check.** If anyone sets `bond-mode` back to `active-backup`, validation fails with "bond-mode must be balance-tlb: active-backup leaves the second uplink idle" and `build_network.py` stops with "Validation failed: nothing was built." (`C2/evidence/curveball-check-catches-active-backup.txt`). The bad files `bad-active-backup`, `bad-bond-mode-missing`, `bad-calls-not-priority`, `bad-priority-unknown-tenant` and `bad-priority-without-speed` keep this checked on every test run. Because the model now rejects `active-backup`, `curveball/experiment.py --mode baseline` cannot run on this version; to repeat the "before" measurement, check out commit `c7d03ea` first.

## 4. What It Costs and What Would Make Us Change It
**Costs.**
- One upload still uses one link. The speed-up only appears with two or more flows, which is how the start-up uploads in practice (several files and people at once).
- `balance-tlb` spreads outgoing traffic only. Traffic coming in to a hypervisor still arrives on one link, so downloads are no faster.
- The call filter reads fixed byte positions inside the VXLAN packet. That works for our VXLAN over IPv4, but it would need changing if the underlay used IPv6 or IP options. It also only knows the ports listed in `priority-traffic`.
- Calls are guaranteed 10% of each link. Unused, that share goes back to the uploads; if calls ever needed more than 10 Mbit/s per link, they would compete again.
- The `sw1`-`sw2` cable now carries traffic all the time, not only after a failure, so monitoring (C5) should watch it.
- There is no "preferred" uplink any more. After a repair the bond does not move back to `sw1`; both links simply send again. Any test or alarm that expects "back on `sw1`" (as in active-backup) must instead check that both links are up and sending.

**What would make us change it.**
- If downloads also need to be faster, we would try `balance-alb`, which also spreads incoming traffic. If Teras Hub buys switches that work as a pair (MLAG), LACP would be the cleaner choice.
- If more applications need priority, we would mark them with DSCP where they enter the network and let the uplinks read the mark, instead of reading ports inside VXLAN.
- If call loss stays above about 1% on real hardware, the cause is not the uplink queue (see the limits above), and we would look at the hypervisors' CPU and OVS datapath first.