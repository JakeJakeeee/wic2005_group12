#!/usr/bin/env bash
# Run every C2 validation test
set -u

PASS=0
FAIL=0

echo "1. Checking YANG schema (pyang --strict)"
# -p C1 lets pyang find C1's 'intent' module.
if pyang --strict -p C1 C2/c2-topology.yang; then
  echo "[OK] pyang --strict passed"
  PASS=$((PASS + 1))
else
  echo "[ERROR] pyang --strict failed"
  FAIL=$((FAIL + 1))
fi

echo ""
echo "2. Checking valid topology (with C1/teras.yaml)"
if python3 C2/validate.py C2/topology.yaml; then
  PASS=$((PASS + 1))
else
  FAIL=$((FAIL + 1))
fi

echo ""
echo "3. Checking invalid topologies (each must be rejected)"
for bad in C2/tests/bad-*.yaml; do
  # A crash or a rejected C1 intent does not prove this topology was rejected.
  output=$(python3 C2/validate.py "$bad")
  status=$?
  echo "$output"
  if [[ $status -eq 1 && "$output" == "[REJECTED] $bad "* ]]; then
    echo "[OK] $bad was correctly rejected."
    PASS=$((PASS + 1))
  elif [[ $status -eq 0 ]]; then
    echo "[ERROR] $bad unexpectedly PASSED!"
    FAIL=$((FAIL + 1))
  else
    echo "[ERROR] Could not validate $bad (exit $status)."
    FAIL=$((FAIL + 1))
  fi
  echo ""
done

echo "=== Summary: $PASS passed, $FAIL failed ==="
[ "$FAIL" -eq 0 ]
