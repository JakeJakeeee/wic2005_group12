# Group 12 curveball evidence

## Why was one uplink idle?

The start-up's two uplinks used **active-backup bonding**. While the primary link was healthy, it carried all outgoing traffic. The backup sent **zero bytes** in all six normal upload rounds, even with eight uploads running together. It took over when the primary link went down.

These results come from the [original network run](before/20261218-174653-938208Z/) recorded on 18 December 2026. Start with [07-summary.txt](before/20261218-174653-938208Z/07-summary.txt) for the results of all nine rounds.

## What the files show

| Evidence | How to read it |
|---|---|
| [01-validation.txt](before/20261218-174653-938208Z/01-validation.txt) | C1 intent and C2 topology validation passed. C3 reported 18/18 IPv4 and IPv6 access checks passed. A failed connection alone cannot prove that a firewall blocked it. |
| [02-bonding-qos.txt](before/20261218-174653-938208Z/02-bonding-qos.txt) | Both hosts used active-backup bonding. On the sending host, `hv1-sw1` was primary and `hv1-sw2` was backup. Neither showed a configured traffic priority queue. |
| [03-udp-blocked.txt](before/20261218-174653-938208Z/03-udp-blocked.txt) | The UDP service on `st2` answered locally and the TCP connection worked. Ten UDP probes from `st1` to port 5004 received no reply. The OpenFlow IPv4 drop counter rose from 2 to 12, supporting the conclusion that the firewall blocked the probes. |

## Upload results

[The experiment](../experiment.py) used `iperf3` to send TCP traffic from `st1` to `st2` on port 443. Each test ran three times. The median is the middle of the three speeds measured at the receiver. For eight streams, the speed is their combined total.

| Raw measurements | Test per round | Median speed | Backup share of bytes sent |
|---|---|---:|---:|
| [04-single-upload.txt](before/20261218-174653-938208Z/04-single-upload.txt) | One stream for 20 seconds | 466.99 Mbps | 0% |
| [05-multiple-uploads.txt](before/20261218-174653-938208Z/05-multiple-uploads.txt) | Eight streams for 20 seconds | 429.26 Mbps | 0% |
| [06-failover.txt](before/20261218-174653-938208Z/06-failover.txt) | Eight streams for 30 seconds with a link failure | 440.90 Mbps | 31.37%–31.58% |

## What happened when the primary link failed?

In all three rounds, the experiment disconnected the primary at about 10 seconds and restored it at about 20 seconds. Traffic switched to the backup and then returned to the primary.

The backup carried about 31% of the bytes because it was active for roughly one third of each round. The percentages describe each link's share of transmitted bytes over the whole test. They do not measure spare capacity or show both links uploading together.

The primary interface recorded **90, 80 and 95 additional transmit drops** across the three rounds. For example, its cumulative `TX dropped` counter rose from 90 to 170 in round two, giving 80 drops. The higher median in the failure test alone does not show that disconnecting a link improved speed.

## What remains unmeasured?

**This run cannot tell us whether a call would be interrupted.** UDP 5004 was blocked, so there are no call packet loss, jitter or arrival gap measurements. The interface drops above cannot tell us how many call packets would be lost.

For a fair comparison, first repeat the uploads with UDP 5004 permitted within the start-up tenant and the original active-backup setup. Then use the same call policy, traffic and failure timing when testing the proposed fix.
