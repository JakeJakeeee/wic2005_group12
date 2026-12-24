"""
Generate C2's bad-*.yaml test files from C2/topology.yaml.
Each bad file = the good topology with exactly ONE mistake.
"""

from pathlib import Path

GOOD = Path("C2/topology.yaml")
OUT_DIR = Path("C2/tests")

MISTAKES = [
    # caught by YANG (C2/c2-topology.yang)
    ("bad-low-mtu.yaml",                  # 1500 cannot fit 1500 + 50 bytes of VXLAN
     "mtu: 9000", "mtu: 1500"),
    ("bad-single-uplink.yaml",            # hv1 has only one uplink -> no backup path
     "uplink: [sw1, sw2]", "uplink: [sw1]"),
    ("bad-unknown-switch.yaml",           # hv1 uplinks to sw9, which does not exist
     "uplink: [sw1, sw2]", "uplink: [sw1, sw9]"),
    ("bad-duplicate-vtep-ip.yaml",        # hv2 reuses hv1's VTEP IP
     "underlay-ip: 10.83.0.2", "underlay-ip: 10.83.0.1"),
    ("bad-unknown-hypervisor.yaml",       # st1 placed on hv9, which does not exist
     "hypervisor: hv1", "hypervisor: hv9"),
    ("bad-unknown-tenant.yaml",           # st1 belongs to a tenant C1 does not have
     "    tenant: startup\n    hypervisor: hv1", "    tenant: ghost-tenant\n    hypervisor: hv1"),
    ("bad-duplicate-ip-in-tenant.yaml",   # st2 reuses st1's IP inside the SAME tenant
     "ip: 10.83.10.2", "ip: 10.83.10.1"),
    ("bad-duplicate-ipv6-in-tenant.yaml", # st2 reuses st1's IPv6 inside the SAME tenant
     "ipv6: fd00:4883:10::2", "ipv6: fd00:4883:10::1"),
    ("bad-ipv6-outside-block.yaml",       # cctv1's IPv6 is outside the group block fd00:4883::/32
     "ipv6: fd00:4883:99::2", "ipv6: fd00:1234::2"),
    ("bad-uplink-speed-zero.yaml",        # an uplink of 0 Mbit/s cannot carry anything
     "uplink-mbps: 100", "uplink-mbps: 0"),
    ("bad-uplink-speed-one.yaml",         # at 1 Mbit/s the ordinary traffic class would get 0 Mbit/s
     "uplink-mbps: 100", "uplink-mbps: 1"),
     
    # curveball (ADR C2-03): the automatic check that the idle uplink stays fixed
    ("bad-active-backup.yaml",            # back to active-backup: the second uplink is idle again
     "bond-mode: balance-tlb", "bond-mode: active-backup"),
    ("bad-bond-mode-missing.yaml",        # no bond-mode: the YANG default is active-backup, so idle again
     "  bond-mode: balance-tlb ", "  # bond-mode removed "),
    ("bad-calls-not-priority.yaml",       # the priority entry no longer matches the calls (UDP 5004)
     "      port: 5004", "      port: 5005"),
    ("bad-priority-unknown-tenant.yaml",  # priority for a tenant C1 does not have
     "      tenant: startup", "      tenant: ghost-tenant"),
    ("bad-priority-without-speed.yaml",   # priority-traffic without uplink-mbps: nothing to share
     "  uplink-mbps: 100 ", "  # uplink-mbps removed "),
     
    # caught by Python checks
    ("bad-ip-outside-subnet.yaml",        # cam1 uses a tenant IP, not a building one
     "ip: 10.83.99.1", "ip: 10.83.10.9"),
    ("bad-vtep-outside-underlay.yaml",    # hv3 VTEP IP is outside 10.83.0.0/24
     "underlay-ip: 10.83.0.3", "underlay-ip: 10.83.5.3"),
    ("bad-ipv6-outside-subnet.yaml",      # cam1 uses a tenant IPv6, not a building one
     "ipv6: fd00:4883:99::1", "ipv6: fd00:4883:10::9"),
]


def main() -> None:
    good_text = GOOD.read_text(encoding="utf-8")

    for name, old, new in MISTAKES:
        # Stop loudly if topology.yaml changed and the text is gone;
        # otherwise we would write a "bad" file that is actually valid.
        if old not in good_text:
            raise SystemExit(f"[ERROR] {name}: could not find {old!r} in {GOOD}")

        bad_text = good_text.replace(old, new, 1)
        (OUT_DIR / name).write_text(bad_text, encoding="utf-8", newline="\n")
        print(f"[WROTE] {OUT_DIR / name}")


if __name__ == "__main__":
    main()
