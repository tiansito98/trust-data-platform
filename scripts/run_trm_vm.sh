#!/usr/bin/env bash
# =============================================================================
# run_trm_vm.sh - actualiza la TRM oficial (Banrep via datos.gov.co) en la VM.
# =============================================================================
# Lo dispara systemd (trust-trm.timer), 3 veces al dia. Antes lo hacia SOLO el
# workflow refresh-trm.yml de GitHub (cron 23:00 UTC), pero el cron de GitHub se
# atrasa horas o se salta: el 2026-12-01 no corrio y el 2-dic el dashboard amanecio
# sin la TRM del dia (ya publicada en datos.gov.co). El workflow queda de respaldo;
# las dos rutas son idempotentes (bronze incremental + rebuild de dim_trm_diaria).
# Liviano: ~15 s, una fila nueva y una tabla de ~1.000 filas.
# =============================================================================
set -uo pipefail
REPO="/home/trust/trust-data-platform"
cd "$REPO" || exit 1
mkdir -p "$REPO/logs"
LOG="$REPO/logs/trm.log"
{
  echo "=== run_trm_vm.sh @ $(date -u '+%Y-%m-%d %H:%M:%S') UTC ==="
  git pull --ff-only origin main >/dev/null 2>&1 || echo "WARN: git pull fallo; codigo actual"
  "$REPO/.venv/bin/python" -m pipelines.bronze.external_trm && \
  "$REPO/.venv/bin/python" -c "from pipelines.silver.build import build_dim_trm_diaria; from pipelines._common import get_engine; build_dim_trm_diaria(get_engine('silver,bronze'))"
  rc=$?
  echo "rc=$rc"
} >> "$LOG" 2>&1
tail -n 400 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit $rc
