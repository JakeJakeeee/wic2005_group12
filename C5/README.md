# C5 · Live monitoring and automatic call priority repair

Prometheus collects counters from the running Mininet network. Grafana displays the six uplinks, transmit drops, repair history and firing alerts. The repair worker runs inside the C4 lab. It uses the existing authenticated gNMI client. Reading the dashboard or requesting metrics cannot trigger a change.

## Start from the repository root

Use a Linux Docker host with Compose v2 or newer, OpenSSL, ports 3000 and 9090 free, and the C4 course image dependencies. Only the Mininet container runs privileged. It mounts the repository read/write just like the original lab. Run only trusted project code in this disposable environment.

```bash
sudo bash C5/start.sh
```

The first start builds a local image from the course image using [the lab Dockerfile](lab/Dockerfile). It needs internet access for Python packages and the base image's APT repositories. The [system tool installer](lab/install-tools.sh) adds missing tools including yanglint, Open vSwitch utilities and traffic measurement commands. Docker caches the dependency layers for later starts. No host Python installation is required for the launcher.

Before starting services the script checks the gRPC, gNMI and Mininet imports, validates C4 intent and runs promtool against the config and alert rules. It then opens the monitored C4 prompt. Use [Grafana](http://127.0.0.1:3000/d/teras-hub/overview) with user `admin` and the temporary password printed at startup. Keep that password out of screenshots. [Prometheus targets](http://127.0.0.1:9090/targets) and [alerts](http://127.0.0.1:9090/alerts) are available on the same host. Wait for C4 startup and at least two scrapes. The target is down until the lab starts.

## Demonstration

1. At `C4>`, enter `monitor-status` and `drift`. Wait for a healthy check. If there are pending C4 changes, review them with `plan` and deploy them with `apply` first.
2. Enter `fault remove-call-priority` once. This C4 test command removes one uplink's filters in the disposable lab. Leave the prompt idle. Observe the pending state, the Prometheus drift alert and three successive observations. C5 issues one gNMI Set and checks traffic and isolation. Verification can take longer than the polling interval.
3. After the repair, use `monitor-status`, `drift` and `apply`. Expect one verified repair, no drift and zero additional Set requests.
4. Enter `test-security` to run [C6](../C6/README.md). Enter `test-curveball` to generate real traffic. Watch both hv1 lines during eight uploads, the cable cut and restoration. The command lock pauses automatic changes, while the independent HTTP reader keeps serving counters. The graph uses a ten-second moving rate, so transitions are smoothed.
5. While the lab is still running, run the command below from another host terminal in the repository root. It checks Grafana health and six Prometheus series per direction, saves samples and requires a verified repair.

```bash
python3 C5/verify_stack.py --require-repair
```

6. Optional safety demonstration after a clean deployment. Enter `fault remove-call-acl`. C5 should report `manual` and leave the ACL untouched. Review `plan` and use C4 `apply` to restore it. The original C4 rollback exercise should run without `--monitor` so its deliberate priority fault remains present.
7. Save dashboard screenshots before typing `exit`. The launcher tears down the disposable services. Session logs remain under `C4/evidence/<UTC>/session.txt` and `monitor.jsonl`. The host check writes `C5/evidence/live-*.json`.

If a previous launcher was interrupted, inspect `sudo docker ps -a --filter label=com.docker.compose.project=teras-c5`. Once that lab is finished, remove only its stale Compose services with `sudo env TERAS_GRAFANA_PASSWORD=cleanup docker compose -f C5/compose.yaml down`. To run C4 without monitoring, use `python3 -B -m C4.tests.lab` in the original course container.

## Measurements and limits

| Signal | Source and meaning |
|---|---|
| Transmit and receive bit rates | Prometheus computes 8 × the ten-second rate of byte counters from each hypervisor's /proc/PID/net/dev. These include VXLAN overhead and background traffic. |
| Transmit drops | The kernel's TX drop counter for each uplink. This does not measure end-to-end UDP loss. |
| Guard state | Validated C1/C2 desired state compared to C4 Get, five seconds between checks while the console is idle. |
| Alerts | Exporter or collector down, drift, disabled repairs, stale checks and increased drops. Visible locally in Grafana and Prometheus. No external notifications are sent. |

Only one complete missing set of four known priority filters qualifies. Three identical observations are required. Partial, multiple or unrelated changes need manual review. The server rejects stale plans and verifies or rolls back failed writes. A failed Set or follow-up verification disables automatic changes for the session. There is a 60-second cooldown, at most three attempts in ten minutes and a lockout on the fourth qualifying incident. Investigate before creating a new lab. Limits live in memory for the session.

## Tests

```bash
python3 -B -m unittest -b -v C5.test_monitor
```

[Offline test output](evidence/offline.txt) covers a real Linux loopback counter, simulated HTTP requests, worker lifecycle and simulated faults through the C4 transaction code. [ADR C5-01](../docs/adr/C5-01-monitoring.md) explains the choice. Only a live run supplies the Mininet and dashboard evidence.

## AI use
- **Tool:** Chatgpt Gemini -- Level 3
I used AI to:
- help design and implement the Prometheus exporter, Grafana dashboard, alert rules and automatic repair logic. Code suggestion for the C4 integration, Docker setup and automated tests. It also helped troubleshoot missing dependencies, draft the decision record and build the evidence page.


