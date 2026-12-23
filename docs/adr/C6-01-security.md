# C6-01 · Bind building identity and verify the management client

Accepted 2026-12-24 · Group 12

## Decision needed
The replacement engineer must keep the building role attached to the correct tenant. A leaked dashboard password must not grant access to network changes.

## Options
We compared checking aggregate role counts with binding the three required names to roles. For management we compared a shared API password with C4's per-session mutual TLS certificates.

## Choice and evidence
C4 now enforces the name and role pairs and retains mutual TLS on loopback. A role swap preserves counts but fails the new check. The initial trusted-client control exposed a missing CA key usage extension under strict OpenSSL validation. Adding certificate-signing usage fixed that control. [C6 tests](../../C6/evidence/offline.txt) then accepted the trusted client and rejected the missing certificate in memory. The [live test](../../C6/README.md) repeats the comparison through gNMI.

## Costs and reconsideration
Renaming a required tenant needs a reviewed code change. Issuing certificates adds startup work and a stolen valid key remains a risk. For persistent operation or several administrators, adopt individual identities, key revocation, role-based access and durable audit records.
