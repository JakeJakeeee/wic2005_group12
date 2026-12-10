# ADR 1: Network Intent Format and YANG 1.1 Validation Schema (C1)

- **Date:** 2026-12-05
- **Status:** Accepted
- **Part:** C1
- **Owner:** Yeaw Jia Ming

## 1. What We Had to Decide and Why It Matters to Teras Hub
We had to decide how to store Teras Hub's desired network state, including our assigned address blocks (`10.83.0.0/16` and `fd00:4883::/32`), isolated tenant overlays and traffic policies. We also hadto decide how to validate changes automatically before deployment. This matters because Teras Hub's only network engineer is leaving, and the replacement engineer needs to edit network configuration safely without memorizing hidden rules. One bad edit—such as reusing a VNI, typing a subnet outside Group 12's `10.83.0.0/16` block, deleting the protected building overlay, or permitting a tenant to reach CCTV and door access—could cause an outage or a physical security breach.

## 2. Options Considered
**Option 1: YAML intent, YANG schema, and a small Python wrapper.** 
Users edit a simple YAML file (`C1/teras.yaml`). The YANG model (`C1/intent.yang`) acts as the rulebook, it checks types, unique IDs, references between items, and the security rules. A short script (`C1/validate.py`) converts the YAML into the JSON format that the checker tool (`yanglint`) understands, then runs it.

**Option 2: JSON intent with the YANG schema, no wrapper.** 
Store the network config directly as JSON and pass it straight to yanglint. This removes the need for `C1/validate.py`, but JSON is harder for humans to edit by hand and does not support comments.

**Option 3: YAML intent with a custom Python script or JSON Schema.** 
Skip YANG completely, load `C1/teras.yaml` in Python, and write manual `if/else` checks for every rule (IP formats, duplicate VNIs, valid tenant names, and forbidden policies). This is familiar and needs no extra tools like `yanglint`, but it lacks built-in networking types (`ietf-inet-types`) and automatic `leafref` checks, making the validation logic harder to maintain as rules grow.

## 3. What We Chose and Our Evidence
We chose **Option 1: YAML (`C1/teras.yaml`) validated against YANG 1.1 (`C1/intent.yang`) via `C1/validate.py`**.
This option keeps the config readable and easy to comment on for a new engineer, while using standard YANG rules (`ietf-inet-types`, `unique`, `leafref`, `when`, and `must`) instead of manual Python checks.

**Evidence (`C1/evidence/test-results.txt`, produced by `bash C1/run_tests.sh`):**
- `pyang --strict` passed with zero warnings.
- `C1/teras.yaml` passed validation (`[PASS]`), confirming overlapping `10.83.10.0/24` subnets are accepted.
- All 7 deliberately broken intent files (`C1/tests/bad-*.yaml`) were rejected by `libyang` (**9 passed, 0 failed**):
  - `bad-building-access.yaml` — rejected by building-protection `must` rule.
  - `bad-cross-tenant.yaml` — rejected by cross-tenant `permit` `must` rule.
  - `bad-missing-building.yaml` — rejected by `count(tenant[role = 'building']) >= 1`.
  - `bad-duplicate-vni.yaml` — rejected by `unique "vni"`.
  - `bad-port-on-icmp.yaml` — rejected by `when` condition on `port`.
  - `bad-unknown-tenant.yaml` — rejected by `leafref` (`../../tenant/name`).
  - `bad-wrong-prefix.yaml` — rejected by `10\.83\..*` prefix pattern.

## 4. What It Costs and What Would Make Us Change It
**Costs.** 
The checker tool (`yanglint`) can't read YAML, so we keep a small script (`C1/validate.py`) that converts the YAML to JSON first. We also have to keep `pyang` and `yanglint` installed in the lab container. The YANG rules are written in XPath, which is harder to debug than ordinary Python checks. Then any new change like if C2 or C4 later need a new field (like switch ports), we must add it to `C1/intent.yang` before `C1/teras.yaml` can use it.

**What would make us change it.** 
If Teras Hub later asks to let `startup` and `research` access each other for a specific shared service (like a shared printer or server), we would update the "no cross-tenant permit" rule in `C1/intent.yang` to allow only approved services, while keeping `building-systems` blocked from everyone. Also, if keeping C1/validate.py up to date becomes too much work whenever the schema changes, we would store the intent directly as JSON, so yanglint can check it without a conversion script
