# ADR C5-01 · Monitor uplinks and restore missing call priority

- **Date:** 24 December 2026 · Evidence updated 28 December 2026 
- **Status:** Accepted
- **Part:** C5
- **Owner:** Titus Tan Yu Fan

## 1. What did Teras Hub need us to decide?

The next engineer needs to see whether both paid uplinks carry traffic and whether a change has removed priority for startup calls. We had to decide which faults the network could safely correct without approval.

## 2. Which options did we consider?

A terminal poller with CSV logs would be simple to run. Prometheus and Grafana would let the engineer compare links over time and see alerts alongside traffic. For recovery, we considered reapplying every difference from intent or restoring only a missing set of call filters. Reapplying everything could change access permissions during an investigation.

## 3. What did we choose and what did we observe?

Prometheus collects counters every two seconds. Grafana displays ten-second transmit and receive rates, drops and alerts. The [02:37 MYT capture](../../C5/evidence/live-20261223-183711-286200Z.json) showed both startup-floor uplinks transmitting at 21.78 and 46.64 Mbit/s. On 28 December, the [06:11 MYT capture](../../C5/evidence/live-20261227-221113-565498Z.json) recorded zero traffic on all six links over ten seconds. All three collectors were up and the two startup uplinks had separate five-minute transmit peaks of 83.62 and 81.42 Mbit/s. We keep quiet windows as evidence. A zero rate alone cannot justify changing the network.

C5 requires three identical observations of exactly one missing set of four call-priority filters. It then submits one gNMI Set through C4 and verifies connectivity and isolation. We removed priority from `hv1-sw1` twice. The [monitor log](../../C4/evidence/20261223-183006-351295Z/monitor.jsonl) shows **29.37 s and 29.44 s** from first detection through verification. When we removed the call ACL, C5 requested manual review. The [session transcript](../../C4/evidence/20261223-183006-351295Z/session.txt) shows the operator approved the restoration and verification passed. The automatic repair count stayed at two.

## 4. What does it cost and when would we reconsider?

Two additional services need resources. Checks pause during interactive commands. A 60-second cooldown, a limit of three attempts per ten minutes and lockout after a failed repair restrict repeated writes. The [safety tests](../../C5/evidence/offline.txt) cover these limits. For unattended operation, we would persist the limits across restarts and deliver alerts to the on-call engineer.
