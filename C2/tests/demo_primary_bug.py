"""
Demo for the curveball: put back the old 'primary' bond setting for this run only,
and show that the --failover load-sharing check catches it.
Run from the repo root inside the course container:
    python3 C2/tests/demo_primary_bug.py
Nothing in the repo is changed; the bug only exists in memory while this runs.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # so "from C2 import ..." works

from C2 import build_network as c                               # C2's own build code

real_underlay = c.underlay_commands                             # keep the real function


def with_primary(plan, hv):
    """The normal underlay commands, plus the old primary setting that caused the bug."""
    cmds = real_underlay(plan, hv)                              # the normal commands
    port = c.uplink_port(hv, plan["hvs"][hv]["uplinks"][0])    # the sw1 uplink, e.g. hv1-sw1
    cmds.insert(cmds.index("ip link set bond0 up"),            # just before the bond comes up
                f"ip link set bond0 type bond primary {port}")  # the old setting
    return cmds


c.underlay_commands = with_primary                              # build() now uses the buggy version
print("=== Demo: balance-tlb WITH the old primary setting (the bug), for this run only ===")
c.gate(c.TOPOLOGY_FILE)                                         # same gate as a normal build
plan = c.make_plan(c.load_yaml(c.INTENT_FILE), c.load_yaml(c.TOPOLOGY_FILE), "bond")   # same plan
c.setLogLevel("output")
net = c.build(plan)                                             # build with the bug
try:
    ok = c.run_failover(net, plan)                              # the same --failover test
finally:
    net.stop()                                                  # always clean up
print("Result:", "PASSED - the check missed the bug" if ok else "FAILED - the check caught the bug")
sys.exit(1 if ok else 0)                                        # exit 0 = the demo worked (bug caught)