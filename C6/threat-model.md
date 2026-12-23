# Teras Hub threat model

Assets include building access and camera traffic, tenant data, the management identity and startup call continuity. The tenants are mutually untrusted. The Docker host, repository maintainers and C4 lab process form the trusted administration boundary. Critical means control of building systems or network administration. High means service disruption or exposure of private data. Medium means degraded service or visibility.

| Event | Impact and damage | Implemented control and demonstration | Remaining risk |
|---|---|---|---|
| Tenant uses a building address | Critical. A tenant could reach CCTV or access devices. | Separate VNIs, C3 deny rules and C2 spoofed-address tests T15/T16. C4 tests delivery and denial on both IP families. | A compromised hypervisor is trusted by the overlay. |
| Engineer swaps the building and startup roles | High. The intent labels the wrong tenant as protected. | C6 binds names to roles in C4. The in-memory role swap must fail before Set. | Direct use of a lower-level builder bypasses this extra check. |
| Duplicate VNI or cross-tenant permit | Critical. Tenant traffic could escape its overlay. | C1 rejects both bad fixtures in C1/evidence/test-results.txt. C4 protects the original rules. | A privileged operator can change the validators. Review code changes. |
| Grafana password leaks | Medium. A reader could inspect operational data or alter visualisation settings. | Loopback host port, random session password, no write route from the exporter to gNMI. Check the Compose bindings. | Local administrators can inspect container settings. Replace the password by ending the lab. |
| Untrusted management client | Critical. Configuration and isolation could be changed. | C4 requires mutual TLS. C6 compares trusted and certificate-free read requests. | A stolen valid client key works until the session or certificate expires. |
| Host password or Docker authority leaks | Critical. An attacker could take control of the privileged lab and mounted files. | Only the Mininet service needs privilege. No host login password is stored in the project. | Host compromise defeats the lab boundary. Restrict host access and rotate leaked credentials. |
| Manual priority deletion or repeated repair | Medium to high. Calls degrade or repeated changes disrupt service. | C5 detects drift, limits writes and stops after failures. Offline tests exercise cooldown, stale plans and failed verification. | Limits reset when the disposable process ends. |
| Cable failure during uploads | High. Calls and transfers may stall. | Bond failover and priority scheduling. C2 records both repair paths and the curveball measures call gaps. | Single-link capacity falls and some call packets are lost. |
