# ADR C6-01 · Protect building identity and authenticate management clients

 **Date:** 26 December 2026 · Evidence updated 29 December 2026 
- **Status:** Accepted
- **Part:** C6
- **Owner:** Titus Tan Yu Fan

## 1. What did Teras Hub need us to decide?

The replacement engineer could accidentally assign the building role to a tenant. A leaked dashboard password could also expose network controls if both services shared credentials. We needed to protect the building systems and control who can read or change network settings.

## 2. Which options did we consider?

Checking role counts in YANG allows an engineer to exchange two roles while keeping the totals unchanged. Binding each required name to its role in C4 catches that mistake. For gNMI we compared a shared management password with mutual TLS using separate client and server certificates.

## 3. What did we choose and what did we observe?

C4 requires `startup` and `research` to keep the tenant role and `building-systems` to keep the building role. Additional tenants are allowed. The gNMI service listens on loopback and requires a certificate issued by the session’s certificate authority. Grafana uses a separate temporary password.

All **six [Docker security tests](../../C6/evidence/docker-20261229-150713-160978197Z.txt) passed**. The trusted TLS client connected. The server recorded a missing client certificate when we omitted it. That specific result matters because gRPC reported only `UNAVAILABLE`.

In the [Mininet session](../../C4/evidence/20261229-150715-012020Z/session.txt), C4 rejected the role swap before Set. Authenticated reads succeeded before and after the certificate-free request failed. IPv4 and IPv6 verification passed, and the final drift check found no changes.

## 4. What does it cost and when would we reconsider?

Renaming a protected tenant requires a code review. Certificates add startup work, and a stolen client key can be used while it remains valid. The [threat model](../../C6/threat-model.md) also identifies privileged host access as a risk. With multiple administrators or a permanent management service, we would introduce individual identities, revocation and durable audit logs.
