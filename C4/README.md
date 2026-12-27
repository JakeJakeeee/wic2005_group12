# C4 — Safe change pipeline

## 1. What I built

I built a Python pipeline that changes the running Teras Hub network through gNMI, a network management API.

[C1/teras.yaml](../C1/teras.yaml) defines tenants and access policies. [C2/topology.yaml](../C2/topology.yaml) defines the network layout, uplinks and call priority. Together they describe what we want. C3 builds the Mininet network with OpenFlow rules. C4 reads that running network to find out what is actually configured.

## 2. How it works

**Type `apply` once to run all four steps.** You can use `plan` first to preview changes.

```text
CHECK    Validate the C1 and C2 files. Stop if either is invalid.
  ↓
PLAN     Read live settings with gNMI Get. Show current → desired.
  ↓
APPLY    Ask for approval, then send only the changes with gNMI Set.
  ↓
VERIFY   Read again and test IPv4, IPv6, allowed traffic and tenant isolation.
```

Idempotency: If the running network already matches the desired configuration, C4 skips unnecessary changes and still performs verification.

Rollback: If deployment fails, C4 attempts to restore the previous network configuration and verifies the recovery.

## 3. Main implementation and testing files

| File | What it does |
|---|---|
| [pipeline.py](pipeline.py) | Checks the files, shows differences, asks for approval and verifies the result. |
| [gnmi_server.py](gnmi_server.py) | Provides the secure gNMI connection, handles one change at a time and manages rollback. |
| [network.py](network.py) | Reads and changes uplinks, bandwidth, call priority and OpenFlow rules. Runs traffic checks. |
| [tests/lab.py](tests/lab.py) | Starts Mininet and gNMI, opens the `C4>` prompt and saves live evidence. |
| [tests/test_pipeline.py](tests/test_pipeline.py) | Tests the Python logic using simulated network settings. It runs without starting Mininet. |

## 4. How to run C4

**Inside Docker** — Start the current network. The lab starts the gNMI client and server together in the container at `127.0.0.1:9339`.

```bash
python3 -B -m C4.tests.lab
```

**At `C4>`** — Enter one command at a time.

| Command | Expected result with the supplied files |
|---|---|
| `plan` | Zero changes because the current network already has the fix. |
| `apply` | Zero Set requests and a fresh verification. |
| `drift` | No differences between saved and running settings. |
| `verify` | Check the live configuration, connectivity and isolation again. |
| `exit` | Stop Mininet and return to Docker. Run `echo $?` immediately to check for exit code `0`. |

### Offline checks [tests/test_pipeline.py](tests/test_pipeline.py)

```bash
export C4_BASELINE=/lab/C4/teras-c4-baseline.zip
python3 -B -m C4.pipeline check
python3 -B -m unittest discover -s C4/tests -v
```

The course image needs Python 3, PyYAML, grpcio, pygnmi, Mininet, OpenSSL, yanglint, Open vSwitch, iproute2, tcpdump and iperf3, with Linux bonding and VXLAN support.


## 5. Test drift, rollback, access rules and bandwidth

**Drift** means the running settings differ from the saved configuration. Start with a matching network. At `C4>`, try these steps in order.

| Command | What to look for |
|---|---|
| `fault remove-call-priority` | Simulate a manual change by removing call priority on one uplink. |
| `drift` | One setting differs. |
| `test-rollback` | Type `test` when prompted. C4 tries the repair, forces verification to fail and rolls back. |
| `drift` | Priority is still missing because it was already off before the repair attempt. |
| `apply` | Review the change. Type `apply` again when prompted to approve the repair. |
| `drift` | No drift remains. |
| `apply` | Zero Set requests. |

Repeat with `fault remove-call-acl` to test the access control list (ACL) that permits start-up calls on UDP port 5004.

### Optional policy example

**These commands change the host copy of `C1/teras.yaml` after approval.** Start with no drift and unused ports. Enter each command separately and review the proposed file and network changes.

```text
policy add startup tcp 8080
policy modify startup tcp 8080 8081
policy remove startup tcp 8081
```

C4 protects the six original policies. Extra permits must stay within one tenant and specify one TCP or UDP port. If you edit the YAML yourself, use `plan` and `apply` to deploy the changes.

### Optional bandwidth example

Change `uplink-mbps` in `C2/topology.yaml` from 100 to 200.
Run `plan` to review the six affected uplinks, then run
`apply` to approve and deploy the changes.

Restore the value to 100 and repeat the pipeline to return
to the original bandwidth.


## 6. Deploy the curveball fix

The old active-backup design sent uploads over one uplink at a time. The fix uses `balance-tlb` to spread simultaneous uploads across both links and gives simulated calls priority when links are busy.

We use a saved baseline topology from commit c7d03ea to demonstrate how C4 automatically upgrades the existing active-backup network to the improved load-balancing network.

```bash
python3 -B -m C4.tests.lab --baseline C4/teras-c4-baseline.zip
```

1. At `C4>`, run `plan`. Expect nine changes covering three bonds and six sets of call priority rules.
2. Run `apply`, review the plan and type `apply` to approve. Expect one gNMI Set and successful verification.
3. Run `apply` again. Expect zero writes.
4. Run `test-curveball` on the improved network. It temporarily disconnects and restores the uplink carrying the simulated call.
5. Run `exit` when finished.

## 7. Where the results are saved

Each lab session creates a new timestamped folder inside C4/evidence/. The session.txt file records commands and testing results. Running test-curveball generates four additional files containing upload performance, video-call quality and failover measurements.

| File | Scenario | How it is tested |
|---|---|---|
| `uploads-0-cut-False.txt` | Call only | Sends UDP call traffic without uploads to measure normal call quality. |
| `uploads-1-cut-False.txt` | Single upload | Runs one TCP upload during a simulated call to measure upload speed and call quality. |
| `uploads-8-cut-False.txt` | Multiple uploads | Runs eight simultaneous TCP uploads during a call to check whether both uplinks share traffic and QoS protects the call. |
| `uploads-8-cut-True.txt` | Link failure | Runs eight uploads during a call, disconnects the uplink carrying the call after 10 seconds and restores it after 20 seconds to check failover and recovery. |

All experiments simulate video calls using UDP port 5004 between `st1` and `st2`. The tests record upload speed, uplink traffic, packet loss, jitter and packet arrival gaps.

- `False` means no uplink is disconnected.
- `True` means one uplink is temporarily disconnected.

## Reflection

**Why checking the configuration alone is insufficient.**
A successful API request does not guarantee that the network
works correctly. C4 reads the configuration again and tests
IPv4, IPv6 connectivity and tenant isolation after deployment.

**Why rollback is important.**
A configuration change may fail halfway through deployment.
C4 saves the previous settings before making changes so that
it can restore them if something goes wrong.

**What C4 currently supports.**
C4 manages bonding, uplink bandwidth, call priority and
supported access policies. Changing IP addresses, VXLAN IDs,
MTU and network topology remains outside the current scope.

**What I learned from deploying the curveball solution.**
The curveball demonstrated the importance of automating
network configuration changes. C4 successfully deployed
load balancing and video-call priority through a single
gNMI Set request. Running the pipeline again produced
zero additional configuration changes.

I also learned that detecting configuration drift is
important because manual changes can cause the running
network to differ from the desired configuration.
C4 can detect these differences and restore the desired
settings after approval.

### AI use
I used ChatGPT to explain gNMI concepts, assist in designing
and implementing the gNMI server and safe change pipeline,
draft testing code, troubleshoot errors and generate the
C4 webpage.

I reviewed the generated code, conducted the live network
experiments and verified the results in the Docker environment.