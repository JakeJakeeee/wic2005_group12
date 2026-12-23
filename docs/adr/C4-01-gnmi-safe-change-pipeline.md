# ADR C4-01: A Safe Change Pipeline with Python and gNMI (C4)

- **Date:** 2026-12-23
- **Status:** Accepted
- **Part:** C4
- **Owner:** Yeaw Jia Ming

## 1. What We Had to Decide and Why It Matters to Teras Hub

The next engineer needs a safe and consistent way to manage network configurations
without configuring each device manually. Manual changes can
introduce mistakes, inconsistent configurations and service
interruptions.

We had to decide how to build an automation pipeline that
validates the desired configuration, compares it with the
running network, applies approved changes through an API and
verifies that the network still works. The pipeline must also
detect manual changes and avoid unnecessary configuration writes.

We also needed to choose a suitable configuration API among
NETCONF, RESTCONF and gNMI.

For the curveball, the pipeline must safely deploy the improved
load-balancing and video-call priority settings while preserving
tenant isolation and network connectivity.

## 2. Options Considered

**Option 1: NETCONF** NETCONF supports configuration validation and confirmed commits. This allows configuration changes to be applied temporarily and automatically reversed if they are not confirmed within a specified time. However, supporting these features requires managing separate candidate configurations and confirmation timers.

**Option2: RESTCONF** RESTCONF uses HTTP requests to read and modify network configurations. It is easy to understand and use. However, if a configuration change requires multiple requests and one fails, we need additional logic to restore the previous settings.

**Option3: gNMI** gNMI uses Get to read the current network configuration and Set to apply multiple changes in a single request. It fits our Python-based network automation pipeline. However, we still need to implement rollback and verification to ensure changes are applied safely.

## 3. What We Chose and Our Evidence

We chose **Option3: gNMI** because one reviewed plan maps directly to one `Set` request. Python lets us reuse the team's validators, OpenFlow rules and traffic tests.

1. **CHECK** validates the policies in `C1/teras.yaml` and the uplink settings in `C2/topology.yaml`.
2. **PLAN** uses `Get` to compare those settings with the running Mininet network and shows each difference.
3. **APPLY** sends only approved changes. The server rejects the plan if the desired or live settings have changed since review.
4. **VERIFY** reads the settings again and uses C3 traffic tests to check IPv4, IPv6 and tenant isolation.

**Recorded C4 results**

- The [deployment log](../../C4/evidence/20261222-101617-919698Z/session.txt) shows that C4 successfully deployed the curveball solution from the historical baseline configuration. A single gNMI `Set` switched three bonds from `active-backup` to `balance-tlb` and enabled call priority on six uplinks. To demonstrate idempotency, a repeating `apply` was sent.
- In the [fault test](../../C4/evidence/20261222-105906-991439Z/session.txt), C4 detected missing call priority on `hv1-sw1`. We forced verification to fail during repair. A fresh `Get` confirmed rollback restored the pre-repair state, with priority still off. A `apply` input later to restore priority and cleared the drift.
- The [configuration change test](../../C4/evidence/20261223-082129-852728Z/session.txt)
  shows that C4 added, modified and removed a startup TCP policy
  (8080 → 8081) and changed all six uplinks from 100 Mbps to
  200 Mbps and back to 100 Mbps through gNMI.

## 4. What It Costs and What Would Make Us Change It

Our gNMI implementation requires us to develop and maintain our own configuration and rollback logic. Although multiple changes are sent in one request, Linux applies them individually. If a change fails halfway, C4 attempts to restore the previous settings and verify that recovery is successful. However, rollback may be interrupted if our gNMI server crashes. We would reconsider NETCONF if future network devices support confirmed commits and Teras Hub requires automatic rollback when the management connection is lost.
