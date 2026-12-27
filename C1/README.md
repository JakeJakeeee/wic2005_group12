# C1 - Intent and schema validation

`teras.yaml` describes the tenants, addresses, overlay IDs (VNIs) and access
policies. The address block for our group is `10.83.0.0/16` and `fd00:4883::/32`.Startup and research share address ranges but use different VNIs.
`intent.yang` defines the rules, including unique VNIs and no cross-tenant
permits. `validate.py` converts the YAML to temporary JSON and asks
`yanglint` to check it before the network is built.

## Tenant Networks

| Network | VNI | IPv4 subnet | IPv6 subnet |
|---|---:|---|---|
| Start-up | 100 | `10.83.10.0/24` | `fd00:4883:10::/64` |
| Research | 200 | `10.83.10.0/24` | `fd00:4883:10::/64` |
| Building systems | 999 | `10.83.99.0/24` | `fd00:4883:99::/64` |

## Access-Control Policies

| Source | Destination | Protocol | Port | Action |
|---|---|---|---|---|
| Start-up | Start-up | TCP | 443 | Permit |
| Start-up | Start-up | UDP | 5004 | Permit |
| Research | Research | TCP | 22 | Permit |
| Building systems | Building systems | UDP | 514 | Permit |
| Start-up | Building systems | Any | Any | Deny |
| Research | Building systems | Any | Any | Deny |

The four permit rules allow services within each network. The two deny rules
block all traffic from the start-up and research networks to building systems.

## Curveball - Two uplinks, one busy

The original network blocked the simulated video call. We added
`allow-startup-video-call` to [teras.yaml](teras.yaml) to permit UDP
destination port 5004 only between devices in the `startup` tenant.
The rule grants no access to research or building systems.

## Run from the repository root

Use the course container with Bash, Python 3, PyYAML, pyang, yanglint and the
ietf-inet-types module. If the YANG modules are outside
`/usr/local/share/yang/modules`, set `YANG_SEARCH_PATH` to their directory.

```bash
python3 C1/validate.py C1/teras.yaml
python3 C1/validate.py C1/tests/bad-duplicate-vni.yaml
bash C1/run_tests.sh
```

The first command should accept the intent (exit 0). The second should
reject the duplicate VNI (exit 1). Exit 2 means the check could not run
properly. Check the file path, dependencies and error message.

The last command checks the schema, the valid intent and seven invalid files.
Expect nine passes if all checks work. An invalid file counts as a pass
only when the validator explicitly rejects it. A missing tool fails the test.

See the [historical results](evidence/test-results.txt) and the
[schema decision](../docs/adr/C1-01-intent-schema.md).

### AI use
Google gemini is used to draft the intent.yang and making the page for C1.
I reviewed the generated code and verified the results myself.