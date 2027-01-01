# Teras Hub network automation — WIC2005 Group 12

Our Mininet network keeps the start-up, research group and building systems
separate, even though the start-up and research group use the same IPv4 and
IPv6 addresses. C4 checks proposed changes, shows a plan, applies approved
changes through gNMI and verifies the running network.

## Rebuild the network

From the repository root on the host, run the [C5 launcher](C5/start.sh).

```bash
sudo bash C5/start.sh
```

At the `C4>` prompt, run these commands one at a time to check connectivity,
tenant isolation and monitoring.

```text
verify
monitor-status
```

When you finish, stop the lab and dashboards.

```text
exit
```

## Team and components

Open a folder for its README with AI use, setup and testing commands.

| Folder | Responsibility | Team member | Student ID |
|---|---|---|---|
| [C1](C1/) | Network intent and YANG validation | Yeaw Jia Ming | 23059808 |
| [C2](C2/) | Redundant uplinks and tenant overlays | Chiong Ke Qian | 23004966 |
| [C3](C3/) | Access control with nftables and OpenFlow | Lau Jia Xin | 23004964 |
| [C4](C4/) | Safe configuration changes through gNMI | Yeaw Jia Ming | 23059808 |
| [C5](C5/) | Monitoring and automatic repair | Titus Tan Yu Fan | 23004883 |
| [C6](C6/) | Security risks, controls and tests | Titus Tan Yu Fan | 23004883 |

## Address block

We use the address blocks of Titus Tan Yu Fan (23004883), the member with
the lowest student ID. Our [network intent](C1/teras.yaml) assigns
`10.83.0.0/16` for IPv4 and `fd00:4883::/32` for IPv6.

## Curveball — Two uplinks, one busy

The second uplink originally waited for a failure. The improved network
shares simultaneous uploads across both uplinks and prioritises the start-up's
simulated video calls on UDP port 5004.

- [Curveball experiments](curveball/) and [recorded results](curveball/evidence/)
- [Architecture decision records for C1–C6](docs/adr/)

## How we work together

We coordinate through WhatsApp and meet whenever necessary. When we disagree,
we discuss the options on WhatsApp and agree on a decision as a group.
