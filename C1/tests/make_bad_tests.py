from pathlib import Path

GOOD = Path("C1/teras.yaml")
OUT_DIR = Path("C1/tests")

MISTAKES = [
    # C1 tests
    ("bad-building-access.yaml",          # a tenant is PERMITTED into building systems
     "    protocol: icmp\n    action: deny",
     "    protocol: icmp\n    action: permit", 1),
    ("bad-duplicate-vni.yaml",            # two tenants share VNI 100
     "vni: 200", "vni: 100", 1),
    ("bad-port-on-icmp.yaml",             # ICMP has no ports
     "source-tenant: research\n    dest-tenant: building-systems\n    protocol: icmp\n",
     "source-tenant: research\n    dest-tenant: building-systems\n    protocol: icmp\n    port: 80\n", 1),
    ("bad-unknown-tenant.yaml",           # policy points at a tenant that does not exist
     "source-tenant: startup", "source-tenant: ghost-tenant", 0),
    ("bad-wrong-prefix.yaml",             # subnet outside our 10.83.0.0/16 block
     "subnet: 10.83.10.0/24", "subnet: 10.99.10.0/24", 0),

    # C2 tests
    ("bad-unknown-hypervisor.yaml",       # st2 placed on hv9, which does not exist
     "hypervisor: hv2", "hypervisor: hv9", 1),
    ("bad-single-uplink.yaml",            # hv1 has only one uplink --> no backup path
     "uplink: [sw1, sw2]", "uplink: [sw1]", 1),
    ("bad-low-mtu.yaml",                  # 1500 cannot fit 1500 + 50 bytes of VXLAN
     "mtu: 9000", "mtu: 1500", 1),
    ("bad-duplicate-endpoint.yaml",       # two devices both called st1
     "name: rs1", "name: st1", 1),
    ("bad-duplicate-vtep-ip.yaml",        # hv1 and hv2 share the same VTEP IP
     "underlay-ip: 10.83.0.2", "underlay-ip: 10.83.0.1", 1),
]


def main() -> None:
    good_text = GOOD.read_text(encoding="utf-8")

    for name, old, new, count in MISTAKES:
        # Stop if teras.yaml changed and the text is no longer there
        if old not in good_text:
            raise SystemExit(f"[ERROR] {name}: could not find {old!r} in {GOOD}")

        bad_text = good_text.replace(old, new, count if count else -1)
        (OUT_DIR / name).write_text(bad_text, encoding="utf-8", newline="\n")
        print(f"[WROTE] {OUT_DIR / name}")


if __name__ == "__main__":
    main()
