C2-01: Backup path uses a Linux bond, not static backup routes


1. What did we have to decide, and why does it matter to Teras Hub?

Each hypervisor (hv1 1F, hv2 2F, hv3 server room) has one cable to sw1 and one to sw2. Two cables are not yet a backup path: something must move the traffic when one dies, on both ends of a conversation. Otherwise one pulled cable cuts off a tenant or the CCTV until someone fixes it by hand, and Teras Hub's only engineer is leaving.



2. Which options did we consider?

- Static backup routes: VTEP IP on lo, one subnet per  switch, a route to each other hypervisor via sw1 (metric 10) and via sw2 (metric 20).
- Linux bond, active-backup: both uplinks become one bond0 with one IP; the link is checked every 100 ms and traffic moves to the other uplink if it dies. sw1 and sw2 are joined by one cable.



3. What did we choose, and what's our evidence?

The bond. We built both from the same intent and ran the same test: st1 pings st2 every 0.1 s for 8 s; after 2 s one cable is pulled, first hv1-sw1 (sender side), then hv2-sw1 (receiver side).

- Bond: 0 of 80 pings lost in both cases, still working with the cable down (C2/evidence/failover-bond.txt).
- Static: every ping after the cut lost (60 of 80) in both cases, until the cable was plugged back (C2/evidence/failover-static.txt).

Static fails because only the hypervisor that lost its cable moves to sw2; the other end keeps sending into the dead port. With the bond the IP and MAC never change, so the other end needs to know nothing.



4. What does it cost?

- Only one uplink is used at a time; the other waits idle. Enough for a small building; LACP would be the next step if more bandwidth is needed.
- The sw1-sw2 cable must stay up for hypervisors on different switches to talk; monitoring (C5) can watch it.
