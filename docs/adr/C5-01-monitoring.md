# C5-01 · Observe uplinks and restore missing call priority

Accepted 2026-12-24 · Group 12

## Decision needed
Teras Hub needs to see whether both paid uplinks carry traffic. An accidental filter deletion can leave startup calls competing with uploads even when both links appear healthy.

## Options
We considered a terminal-only poller writing CSV and a Prometheus exporter with Grafana. For recovery we compared reapplying all drift with restoring only a single missing set of call filters.

## Choice and evidence
Prometheus reads namespace counters every two seconds. Grafana displays rates, drops and alerts. Inside C4 a separate worker confirms the same missing set three times and submits one checked gNMI transaction. [Offline tests](../../C5/evidence/offline.txt) exercise the background loop, a single successful repair, rejection of unrelated changes and rollback after simulated delivery failure. The [live procedure](../../C5/README.md) records Prometheus results separately.

## Costs and reconsideration
Two extra services need local ports and storage during the demo. Repairs pause while the engineer runs a command. A cooldown, three-attempt budget and session lockout limit repeated writes. Reconsider persistent rate limits, streaming telemetry and external alert delivery if this moves to multiple buildings or unattended production use.
