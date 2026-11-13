#!/usr/bin/env bash
# Verificación de recuperación de flota (cron diario).
#
# Contexto: el 2026-11-13 se revirtió el gate de vigencia (que dejaba
# opportunities=0 y auto-pausaba la flota) y se reactivaron 190 fuentes.
# Este reporte comprueba que el scheduler efectivamente las corre y que el
# catálogo crece.
#
# Uso:  ./verificar_flota.sh            (ventana 24h)
#       SINCE_HOURS=6 ./verificar_flota.sh
set -uo pipefail

cd /srv/apps/convocaradar || exit 1
SINCE_HOURS="${SINCE_HOURS:-24}"
BASELINE_OPPS="${BASELINE_OPPS:-346}"

psql_q() {
  docker exec convocaradar-postgres-1 sh -c \
    "PGPASSWORD=\$POSTGRES_PASSWORD psql -U convocaradar -d convocaradar -tAF'|' -c \"$1\"" 2>/dev/null
}

opps=$(psql_q "select count(*) from opportunities")
runs=$(psql_q "select count(*) from source_runs where started_at > now() - interval '${SINCE_HOURS} hours'")
sources_run=$(psql_q "select count(distinct source_id) from source_runs where started_at > now() - interval '${SINCE_HOURS} hours'")
paused=$(psql_q "select count(*) from sources where auto_paused")
active=$(psql_q "select count(*) from sources where enabled and not auto_paused")
pending=$(psql_q "select count(*) from pending_opportunities where status='pending'")
drained=$(psql_q "select count(*) from pending_opportunities where status='done'")
new_opps=$(psql_q "select count(*) from opportunities where first_seen_at > now() - interval '${SINCE_HOURS} hours'")
errs=$(docker logs --since "${SINCE_HOURS}h" convocaradar-worker-1 2>&1 | grep -ciE "traceback|exception")
disk=$(df -h / | awk 'NR==2 {print $4" libres ("$5")"}')

opps=${opps:-0}; runs=${runs:-0}; sources_run=${sources_run:-0}
paused=${paused:-0}; active=${active:-0}; pending=${pending:-0}
drained=${drained:-0}; new_opps=${new_opps:-0}; errs=${errs:-0}

delta=$((opps - BASELINE_OPPS))

verdict="PASS"
if [ "$sources_run" -lt 100 ] || [ "$new_opps" -lt 1 ]; then
  verdict="FAIL"
elif [ "$runs" -lt 150 ]; then
  verdict="WARN"
fi

out="reports/flota-$(date -u +%Y-%m-%dT%H%MZ).md"
{
  echo "# Verificación de recuperación de flota"
  echo
  echo "Generado: $(date -u '+%Y-%m-%d %H:%M UTC') · ventana: ${SINCE_HOURS}h"
  echo
  echo "**Veredicto: $verdict**"
  echo
  echo "| Métrica | Valor |"
  echo "|---|---|"
  echo "| Corridas en la ventana | $runs |"
  echo "| Fuentes distintas que corrieron | $sources_run |"
  echo "| Fuentes activas / pausadas | $active / $paused |"
  echo "| Oportunidades nuevas | $new_opps |"
  echo "| Catálogo total | $opps (delta vs $BASELINE_OPPS: $delta) |"
  echo "| Cola: pendientes / drenadas | $pending / $drained |"
  echo "| Errores en logs del worker | $errs |"
  echo "| Disco | $disk |"
  echo
  echo "## Criterio"
  echo "- **FAIL** si corrieron menos de 100 fuentes o no hubo oportunidades nuevas."
  echo "- **WARN** si hubo menos de 150 corridas."
  echo "- **PASS** en otro caso."
} > "$out"

cat "$out"
