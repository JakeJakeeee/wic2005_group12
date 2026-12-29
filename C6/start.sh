#!/usr/bin/env bash
# Use the same Python environment as the monitored lab, without starting dashboards.
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# > 1 )) || [[ $# == 1 && $1 != --tests-only ]]; then
    echo "Usage: bash C6/start.sh [--tests-only]" >&2
    exit 2
fi

for file in C5/lab/{Dockerfile,install-tools.sh,requirements.txt} C6/{security,test_security}.py C4/tests/lab.py; do
    if [[ ! -r "$file" ]]; then
        echo "Missing required project file: $file" >&2
        exit 1
    fi
done
image=teras-c6-lab:local
docker build --tag "$image" C5/lab
mkdir -p C6/evidence
log="C6/evidence/docker-$(date -u +%Y%m%d-%H%M%S-%NZ).txt"
echo "Saving container test results to $log"
# Loopback is sufficient for the TLS and gNMI tests. They require no privileges.
docker run --rm --network none -v "$PWD:/lab:ro" -w /lab --entrypoint python3 \
    "$image" -B -u -m unittest -v C6.test_security 2>&1 | tee "$log"
if ! grep -qx 'OK' "$log"; then
    echo "The full C6 suite did not complete without skips. Check $log." >&2
    exit 1
fi
if [[ ${1:-} == --tests-only ]]; then
    exit 0
fi

echo "At C4> enter verify, test-security, drift and exit, one at a time."
exec docker run -it --rm --network none --privileged -v "$PWD:/lab" -w /lab \
    "$image" python3 -B -u -m C4.tests.lab
