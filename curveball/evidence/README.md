# Group 12 curveball evidence | Two uplinks, one busy

## 1. Investigation objective

The start-up wants faster uploads while staff are on video calls, even if one uplink fails. We investigated why one link stayed idle and whether it could carry traffic when the other failed.


## 2. Original network configuration

The start-up device `st1` on `hv1` uploaded data to `st2` on `hv2`. Each hypervisor had one uplink to each of two switches. Linux grouped the links into a single interface called `bond0`.

| Sending interface | Connected switch | Role |
|---|---|---|
| `hv1-sw1` | `sw1` | Primary, used while healthy |
| `hv1-sw2` | `sw2` | Backup, used if the primary failed |

The original OpenFlow rules allowed TCP port 443 within the start-up tenant. UDP port 5004, selected for simulated video calls, was blocked by the existing OpenFlow access policy.

## 3. Experiment methodology

[The experiment script](../experiment.py) ran in `original` mode. It checked the configuration and access rules, then used `iperf3` on TCP port 443 to simulate uploads. Each upload scenario ran three times.

- **Receiver throughput** measures how many megabits per second (Mbps) reached `st2`. With eight streams, it combines all eight speeds.
- **TX share** measures each link's share of outgoing bytes. We subtracted its starting byte counter from its ending counter, then divided by the total bytes sent across both links. A 100% share does not tell us whether the link reached its maximum speed.

## 4. Evidence and results

### 4.1 Configuration validation

[01-validation.txt](before/20261218-174653-938208Z/01-validation.txt) records the checks before the upload tests. C1 intent and C2 topology validation passed. C3 reported **18/18** IPv4 and IPv6 access checks passed.

### 4.2 Bonding and QoS investigation

[02-bonding-qos.txt](before/20261218-174653-938208Z/02-bonding-qos.txt) shows that both uplinks on each hypervisor were up. Both bonds used **active-backup** mode and selected the link to `sw1`. The queue settings showed no dedicated traffic prioritization (QoS) on either inspected `hv1` uplink.

Before the upload tests, the cumulative TX counters already showed 18,263,846 bytes on the primary and 176 bytes on the backup. Only the **change** in each counter during a round tells us how many bytes it sent in that round.

### 4.3 UDP access policy verification

[03-udp-blocked.txt](before/20261218-174653-938208Z/03-udp-blocked.txt) shows that TCP connectivity worked and the UDP service on `st2` answered a local echo test. Then `st1` sent 10 UDP probes to `st2` on port 5004. No reply arrived, and the OpenFlow default IPv4 drop counter rose from 2 to 12.

The 10 extra drops match the 10 probes. Therefore, this supports the conclusion that the original policy blocked UDP 5004.

### 4.4 Single upload experiment

[04-single-upload.txt](before/20261218-174653-938208Z/04-single-upload.txt) establishes the speed and path of one TCP stream over 20 seconds. In round one, the primary sent 1,257,051,173 bytes. The backup counter stayed at 176 bytes from start to finish. The backup also sent zero bytes in rounds two and three. This confirms that the existing active-backup bonding mode provides redundancy but does not distribute traffic across both uplinks. These measurements serve as baseline evidence for evaluating the proposed curveball solution.

### 4.5 Multiple upload experiment

[05-multiple-uploads.txt](before/20261218-174653-938208Z/05-multiple-uploads.txt) tests whether eight simultaneous TCP streams would use both links over the same 20 seconds. All three rounds still used only the primary. TCP also resent more data segments, with 19,795–20,809 retransmissions per round compared with 940–1,061 for one stream. This confirms that the existing active-backup bonding mode does not distribute traffic across both uplinks, even under concurrent uploads.

### 4.6 Failover and recovery experiment

[06-failover.txt](before/20261218-174653-938208Z/06-failover.txt) records eight streams running for 30 seconds. All three rounds followed the same sequence.

| Approximate time | Event | Recorded behaviour |
|---|---|---|
| 0–10 seconds | Both uplinks were up | The primary carried the uploads. |
| 10–20 seconds | The experiment disconnected the primary | The backup took over. Its TX counter increased while the primary's stayed flat between samples. |
| 20–30 seconds | The experiment restored the primary | Traffic returned to the primary. |

During the three failover tests, the primary uplink dropped 90, 80 and 95 outgoing packets respectively. Although the backup uplink successfully took over in every test, some packets were dropped during the switching process. The exact failover time was not measured because the experiment checked the active uplink approximately one second after disconnecting the primary link.

## 5. Performance comparison

[07-summary.txt](before/20261218-174653-938208Z/07-summary.txt) combines all nine rounds. Speeds below are in Mbps at the receiver.

| Scenario | Round 1 | Round 2 | Round 3 | Median | Backup TX share |
|---|---:|---:|---:|---:|---:|
| One upload | 465.37 | 467.84 | 466.99 | **466.99** | 0% |
| Eight uploads | 425.96 | 444.99 | 429.26 | **429.26** | 0% |
| Eight uploads with failure | 437.95 | 442.55 | 440.90 | **440.90** | 31.37%–31.58% |

The combined median for eight uploads was **8.08% lower** than the single-upload median. The failure test ran longer and used separate rounds. Its higher median compared with eight normal uploads does not establish that disconnecting a link increased speed.

## 6. Root cause analysis

The original network uses active-backup bonding, which allows only one uplink to transmit traffic at a time. Even when eight uploads were running simultaneously, all upload traffic passed through the primary uplink, while the backup remained idle.

During the 30-second failover test, the backup uplink carried approximately 31% of the transmitted data because it was active for about 10 seconds. Once the primary uplink was restored, traffic switched back to it.

This confirms that the existing network provides a backup path when a link fails but cannot use both uplinks simultaneously to improve upload speed.

## 7. Limitations

The original access policy blocked UDP port 5004, preventing us from
simulating video calls. Therefore, we could not measure video-call
packet loss, jitter or the maximum gap between arriving packets.

The packet drops recorded during the TCP upload tests cannot be used
to determine video-call quality.
