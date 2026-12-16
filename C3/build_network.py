
"""
C3 Main Program: Teras-Hub Network and ACL Demonstration

Modules:
- network_builder.py : builds the Mininet network and VXLAN overlay
- static_acl.py       : installs nftables ACL rules
- openflow_acl.py     : installs OVS/OpenFlow ACL rules
- acl_tests.py        : tests policies and measures performance
"""

import argparse
import subprocess
import sys
import time

from mininet.cli import CLI
from mininet.log import setLogLevel

import network_builder as nb
from static_acl import apply_acl_static
from openflow_acl import apply_acl_openflow
from acl_tests import run_acl_tests


def validate():
    """Validate C1 intent and C3 topology before building."""
    print("\n*** Validating C1 intent and C3 topology")

    result = subprocess.run([
        sys.executable,
        "C3/validate.py",
        nb.TOPOLOGY_FILE,
    ])

    if result.returncode != 0:
        raise SystemExit("Validation failed. Network was not built.")


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Build and test the Teras-Hub C3 network."
    )

    parser.add_argument(
        "--backup",
        choices=nb.BACKUP_MODES,
        default="bond",
        help="Underlay backup mode (default: bond)",
    )

    parser.add_argument(
        "--acl",
        choices=nb.ACL_MODES,
        default="static",
        help="ACL implementation (default: static)",
    )

    parser.add_argument(
        "--no-cli",
        action="store_true",
        help="Exit after testing instead of opening Mininet CLI",
    )

    return parser.parse_args()


def main():
    args = parse_arguments()
    setLogLevel("info")

    net = None
    plan = None

    try:
        # 1. Validate before creating the network.
        validate()

        # 2. Read the intent and topology.
        intent = nb.load_yaml(nb.INTENT_FILE)
        topology = nb.load_yaml(nb.TOPOLOGY_FILE)

        # 3. Generate the network plan.
        plan = nb.make_plan(
            intent,
            topology,
            args.backup,
            args.acl,
        )

        print("\n*** C3 Configuration")
        print(f"Backup mode : {args.backup}")
        print(f"ACL mode    : {args.acl}")
        print(f"Hypervisors : {len(plan['hvs'])}")
        print(f"Endpoints   : {len(plan['eps'])}")
        print(f"Policies    : {len(plan['policies'])}")

        # 4. Build the Mininet network.
        print("\n*** Building Mininet network")
        net = nb.build(plan)

        # 5. Install the selected ACL implementation.
        if args.acl == "static":
            print("\n*** Installing nftables ACL")
            start = time.perf_counter()
            setup_ms = apply_acl_static(net, plan)

        elif args.acl == "openflow":
            print("\n*** Installing OpenFlow ACL")
            start = time.perf_counter()
            setup_ms = apply_acl_openflow(net, plan)

        else:
            setup_ms = 0
            print("\n*** ACL disabled")

        plan["acl_setup_ms"] = setup_ms

        print(f"ACL installation time: {setup_ms:.2f} ms")

        # 6. Run policy tests when ACL is enabled.
        if args.acl != "none":
            print("\n*** Running ACL tests")
            results = run_acl_tests(net, plan)

            passed = sum(1 for _, ok, _ in results if ok)
            failed = len(results) - passed

            print("\n*** Final Test Result")
            print(f"Passed: {passed}/{len(results)}")
            print(f"Failed: {failed}/{len(results)}")

        # 7. Open the Mininet CLI for manual testing.
        if not args.no_cli:
            print("\n*** Network is ready. Entering Mininet CLI.")
            CLI(net)

    except KeyboardInterrupt:
        print("\n*** Interrupted by user")

    finally:
        print("\n*** Cleaning up")

        if plan is not None:
            nb.cleanup_ovs(plan)

        if net is not None:
            net.stop()

        print("*** C3 stopped")


if __name__ == "__main__":
    main()
