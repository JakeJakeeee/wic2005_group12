#!/usr/bin/env bash
# Retain the versions already supplied by the course image.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

declare -A packages=(
    [ip]=iproute2 [tc]=iproute2 [ss]=iproute2 [bridge]=iproute2
    [brctl]=bridge-utils [ifconfig]=net-tools [sysctl]=procps
    [ethtool]=ethtool [iperf3]=iperf3 [tcpdump]=tcpdump
    [openssl]=openssl [mnexec]=mininet
    [ovs-ofctl]=openvswitch-common [ovs-vsctl]=openvswitch-common
    [ovsdb-tool]=openvswitch-common [ovsdb-server]=openvswitch-common
    [ovs-vswitchd]=openvswitch-switch
)
schema=/usr/share/openvswitch/vswitch.ovsschema
declare -A needed=()
for tool in "${!packages[@]}"; do
    if ! command -v "$tool" >/dev/null; then
        needed[${packages[$tool]}]=1
    fi
done
if [[ ! -r "$schema" ]]; then
    needed[openvswitch-switch]=1
fi

if ! command -v yanglint >/dev/null || (( ${#needed[@]} )); then
    apt-get update
    if ! command -v yanglint >/dev/null; then
        # Ubuntu and Debian package the CLI by the libyang major version.
        for candidate in libyang2-tools libyang3-tools libyang4-tools; do
            if apt-get --simulate install "$candidate" >/dev/null 2>&1; then
                needed[$candidate]=1
                break
            fi
        done
        if [[ -z "${needed[$candidate]:-}" ]]; then
            echo "No libyang tools package found in the course image's APT repositories." >&2
            exit 1
        fi
    fi
    apt-get install -y --no-install-recommends "${!needed[@]}"
    rm -rf /var/lib/apt/lists/*
fi

for tool in yanglint "${!packages[@]}"; do
    command -v "$tool" >/dev/null || { echo "Missing lab tool: $tool" >&2; exit 1; }
done
[[ -r "$schema" ]] || { echo "Missing OVS schema: $schema" >&2; exit 1; }
yanglint --version
