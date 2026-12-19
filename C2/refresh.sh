#!/usr/bin/env bash
# C2: rerun every C2 test from the intent, save each result in C2/evidence,
set -u

EV=C2/evidence
export TZ="MYT-8"
BUILD="python3 -u C2/build_network.py"
KEEP=""
if [ "${1:-}" = "--keep" ]; then
  KEEP="${2:-}"
  if ! [[ "$KEEP" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "Usage: bash C2/refresh.sh --keep <name>   (letters, digits, . _ - only)"; exit 1
  fi
  if [ -e "$EV/history/$KEEP" ]; then
    echo "$EV/history/$KEEP already exists; snapshots are never overwritten. Pick another name."; exit 1
  fi
fi

if [ ! -f C2/build_network.py ]; then
  echo "Run this from the repo root (the folder with C1/ and C2/)."; exit 1
fi
if ! command -v mn >/dev/null; then
  echo "Mininet not found: run this inside the course container."; exit 1
fi

ok()   { printf '[OK]         %-24s %s\n' "$1" "$2"; }
fail() { printf '[UNEXPECTED] %-24s %s\n' "$1" "$2"
         echo "Stopped. Look at $EV/$1, then rerun. Old files: git restore $EV"; exit 1; }
clean(){ mn -c >/dev/null 2>&1; }      # remove anything left from the last Mininet run
count(){ grep -c -- "$1" "$EV/$2" || true; }   # how many lines match

echo "=== C2 refresh: $(date '+%Y-%m-%d %H:%M %Z') ==="

# 1. Topology rules: good file passes, every bad file is rejected
python3 C2/tests/make_bad_tests.py >/dev/null
bash C2/run_tests.sh > "$EV/validation-tests.txt" 2>&1
line=$(grep "=== Summary" "$EV/validation-tests.txt")
case "$line" in *", 0 failed"*) ok validation-tests.txt "$line" ;;
                 *) fail validation-tests.txt "${line:-no summary}" ;; esac

# 2. Gate: two wrong topologies are stopped and nothing is built
clean
$BUILD --topology C2/tests/bad-low-mtu.yaml        >  "$EV/gate.txt" 2>&1
$BUILD --topology C2/tests/bad-unknown-tenant.yaml >> "$EV/gate.txt" 2>&1
left=$(ip link show | grep -c "hv1\|sw1" || true)  # interfaces left behind (must be 0)
echo "$left" >> "$EV/gate.txt"
stopped=$(count "nothing was built" gate.txt)
if [ "$stopped" -eq 2 ] && [ "$left" -eq 0 ]; then ok gate.txt "2/2 stopped, nothing built"
else fail gate.txt "stopped $stopped/2, interfaces left: $left"; fi

# 3. Isolation on the final design (2 switches, bond)
clean
$BUILD --test > "$EV/isolation-bond.txt" 2>&1
line=$(grep "=== Summary" "$EV/isolation-bond.txt")
case "$line" in *", 0 failed"*) ok isolation-bond.txt "$line" ;;
                 *) fail isolation-bond.txt "${line:-no summary}" ;; esac

# 4. VXLAN demo: 3 pings work, the one with the VTEP switched off fails
clean
$BUILD --script C2/demo_vxlan.cli > "$EV/vxlan-demo.txt" 2>&1
works=$(count " 0% packet loss" vxlan-demo.txt); lost=$(count "100% packet loss" vxlan-demo.txt)
if [ "$works" -eq 3 ] && [ "$lost" -eq 1 ]; then ok vxlan-demo.txt "3 work, 1 lost (VTEP off)"
else fail vxlan-demo.txt "works $works (want 3), lost $lost (want 1)"; fi

# 5. Failover with the bond: must survive a pulled cable on either side
clean
$BUILD --failover > "$EV/failover-bond.txt" 2>&1
yes=$(count "survives cable cut: YES" failover-bond.txt)
shared=$(count "^Load sharing after .*: OK," failover-bond.txt)   # balance-tlb: both uplinks send again
if [ "$yes" -eq 2 ] && [ "$shared" -eq 2 ]; then ok failover-bond.txt "$(grep -h '^F[12]' "$EV/failover-bond.txt" | sed 's/ pings.*//' | paste -sd ';' -); load sharing back 2/2"
else fail failover-bond.txt "survived $yes/2, load sharing back $shared/2"; fi

# 6. Failover with static routes: expected to break
clean
$BUILD --backup static --failover > "$EV/failover-static.txt" 2>&1
no=$(count "survives cable cut: NO" failover-static.txt)
if [ "$no" -eq 2 ]; then ok failover-static.txt "broken in 2/2 cases, as expected"
else fail failover-static.txt "expected 2 broken cases, got $no"; fi

# 7. MTU demo: only the full-size ping with switch ports at 1500 fails
clean
$BUILD --script C2/demo_mtu.cli > "$EV/mtu-bond.txt" 2>&1
works=$(count " 0% packet loss" mtu-bond.txt); lost=$(count "100% packet loss" mtu-bond.txt)
if [ "$works" -eq 4 ] && [ "$lost" -eq 1 ]; then ok mtu-bond.txt "4 work, 1 black-holed"
else fail mtu-bond.txt "works $works (want 4), lost $lost (want 1)"; fi

clean

# Snapshot (only with --keep): copy what we just measured, plus when and from which commit
if [ -n "$KEEP" ]; then
  mkdir -p "$EV/history/$KEEP"
  cp "$EV"/validation-tests.txt "$EV"/gate.txt "$EV"/isolation-bond.txt "$EV"/vxlan-demo.txt \
     "$EV"/failover-bond.txt "$EV"/failover-static.txt "$EV"/mtu-bond.txt "$EV/history/$KEEP/"
  {
    echo "label: $KEEP"
    echo "date: $(date '+%Y-%m-%d %H:%M %Z')"
    echo "commit: $(git rev-parse --short HEAD 2>/dev/null || echo 'unknown (git not installed in the container)')"
  } > "$EV/history/$KEEP/info.txt"
  ok "history/$KEEP" "snapshot kept"
fi

# 8. Pages, from the intent and the evidence we just saved
python3 docs/make_site.py >/dev/null && python3 C2/make_page.py >/dev/null \
  && ok "docs/c2/index.html" "page regenerated" || fail "docs/c2/index.html" "page not generated"

echo "=== Done. Check with: git diff --stat C2/evidence docs ==="
