#!/usr/bin/env bash
# Start an isolated, disposable dashboard and an interactive course lab.
set -euo pipefail
cd "$(dirname "$0")/.."
export TERAS_GRAFANA_PASSWORD="$(openssl rand -hex 16)"
: "${TERAS_GRAFANA_PASSWORD:?Cannot generate Grafana credential}"
compose=(docker compose -f C5/compose.yaml)
"${compose[@]}" config --quiet
existing=$("${compose[@]}" ps -aq)
if [[ -n "$existing" ]]; then
  echo "An existing teras-c5 project is present. See C5/README.md for cleanup." >&2
  exit 1
fi
echo "Building the Mininet lab with gRPC, gNMI, yanglint and network tools..."
"${compose[@]}" build lab
trap '"${compose[@]}" down' EXIT
"${compose[@]}" run --rm --no-deps --entrypoint python3 lab -B -m C4.pipeline check
"${compose[@]}" run --rm --no-deps --entrypoint /bin/promtool prometheus check config /etc/prometheus/prometheus.yml
"${compose[@]}" up -d prometheus grafana
printf '\nGrafana http://127.0.0.1:3000/d/teras-hub/overview\nUser admin   Temporary password %s\nPrometheus http://127.0.0.1:9090/alerts\n\n' "$TERAS_GRAFANA_PASSWORD"
echo "Use fault remove-call-priority at C4> to demonstrate repair. Type exit to stop."
"${compose[@]}" run --rm --use-aliases lab
