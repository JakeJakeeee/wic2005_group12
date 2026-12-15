#!/usr/bin/env bash
set -u

PASS=0
FAIL=0

echo "1. Checking YANG schema (pyang --strict)"
if pyang --strict -p "${YANG_SEARCH_PATH:-/usr/local/share/yang/modules}" C1/intent.yang; then
  echo "[OK] pyang --strict passed"
  PASS=$((PASS + 1))
else
  echo "[ERROR] pyang --strict failed"
  FAIL=$((FAIL + 1))
fi

echo ""
echo "2. Checking valid intent"
if python3 C1/validate.py C1/teras.yaml; then
  PASS=$((PASS + 1))
else
  FAIL=$((FAIL + 1))
fi

echo ""
echo "3. Checking invalid intents"
for bad in C1/tests/bad-*.yaml; do
  # Python crashes can also exit 1, so require the validator's rejection message.
  output=$(python3 C1/validate.py "$bad")
  status=$?
  echo "$output"
  if [[ $status -eq 1 && "$output" == "[REJECTED] "* ]]; then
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
exit "$FAIL"
