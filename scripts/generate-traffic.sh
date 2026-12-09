#!/usr/bin/env bash
set -euo pipefail

cleanup() {
  printf '\n[INFO] Stopping traffic generator.\n'
}
trap cleanup EXIT INT TERM

APP_URL="${APP_URL:-http://localhost:8000}"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-1}"
ITERATIONS="${ITERATIONS:-0}"

command -v curl >/dev/null 2>&1 || {
  printf '[ERROR] curl is required\n' >&2
  exit 1
}

items=("observability-pack" "compute-node" "ebs-volume" "alb-ingress")
methods=("card" "upi" "invoice")

printf '[INFO] Generating observability traffic against %s (interval=%ss, iterations=%s)\n' \
  "${APP_URL}" "${INTERVAL_SECONDS}" "${ITERATIONS}"

count=0
while true; do
  count=$((count + 1))
  item="${items[$((count % ${#items[@]}))]}"
  method="${methods[$((count % ${#methods[@]}))]}"
  qty="$(( (count % 4) + 1 ))"

  # Periodic catalog reads for cache hit/miss metrics
  curl -fsS "${APP_URL}/api/catalog" >/dev/null || true

  # Every 10th request simulates a payment failure; every 7th simulates extra latency
  sim_error="false"
  if (( count % 10 == 0 )); then
    sim_error="true"
  fi
  if (( count % 7 == 0 )); then
    curl -fsS "${APP_URL}/api/simulate/latency?delay_ms=350" >/dev/null || true
  fi

  status_code="$(
    curl -s -o /dev/null -w "%{http_code}" \
      -X POST "${APP_URL}/api/orders" \
      -H "Content-Type: application/json" \
      -d "{\"item\":\"${item}\",\"quantity\":${qty},\"payment_method\":\"${method}\",\"simulate_error\":${sim_error}}" || true
  )"

  printf '[%04d] POST /api/orders item=%s method=%s sim_error=%s status=%s\n' \
    "${count}" "${item}" "${method}" "${sim_error}" "${status_code}"

  if (( ITERATIONS > 0 && count >= ITERATIONS )); then
    break
  fi
  sleep "${INTERVAL_SECONDS}"
done
