# Scraper Pipeline — 021 Optimization

> Estado actual (2026-10-10): vigente. Los componentes del ciclo 021 (sweep concurrente, presupuesto por dominio, métricas y cadena de migraciones 0012–0014) conservan cobertura en `apps/api/tests/` (`test_sweep_tier_concurrency.py`, `test_domain_budget.py`, `test_metrics_sweep.py`, `test_migrations_chain.py`, familia `test_scraper_*`).
> Las familias `test_023_*` y `test_026`–`test_040` (`*_batch_parse`, `*_batch_seeds`) amplían semillas y lotes sin reemplazar esta arquitectura.

## Overview
Pipeline was starving: sequential `_run_periodic_source_sweep` took 45-60m for 75 due sources (>30m interval), only 30/91 ran daily. ~20m/day sync HEAD blocking + 25s/source serial embeddings wasted.

## Architecture after 021

### Parallel Sweep (REQ-SP-01)
`apps/api/app/main.py:_run_periodic_source_sweep` uses `asyncio.Semaphore(6)` capped by `SCRAPING_MAX_CONCURRENCY` (default 6, `max(1, min(6, config))`). Each source gets its own DB session. Wall-time target <15m for 75 sources. `SCRAPING_MAX_CONCURRENCY=1` restores sequential for rollback.

### Priority Queue (REQ-PQ-01)
`scraper/priority_queue.py:PriorityQueue` orders by tier `strategic(0) > complementary(1) > experimental(2) > untiered(3)`, staleness second. Dedup by id, defers domain-throttled to next cycle. `build_priority_queue(due_sources).drain_ordered()` wired into sweep so strategic always first. Overhead <500ms for 89 sources.

### Bulk Dedup (REQ-OI-02)
`services/opportunity.py:preload_external_ids` + `clear_bulk_cache` — 1 query/source instead of N. Wired in `scraper/runner.py:_persist_opportunities`: preload per-source external_id sets before loop, clear after batch. Falling back to 20-chunk retry on rate-limit.

### Domain Budget & Playwright Isolation (REQ-CF-02, REQ-CF-01)
`scraper/domain_budget.py:DomainBudgetManager` — per-domain token bucket (max_concurrent + delay_seconds), thread-safe, fnmatch globs. Singleton `get_domain_budget()`. Playwright isolated via `scraper/playwright_pool.py:PlaywrightBrowserPool` (slot acquire/release, crash in A does not affect B). Connectors delegate budget check; shared `httpx.AsyncClient` from `core/http_client.py` reused (no per-request sync clients).

### Batch AI (REQ-OI-02)
`services/embeddings.py:EmbeddingBatchService` + `build_embeddings_batch` chunk 32 (retry chunk 20). `core/ai.py:extract_opportunities_structured_batch` chunk 20 concurrent gather. p95 <5s per source (was 25s). Local-first fallback when `LLM_PROVIDER=local`.

### Source Health (REQ-SH-01/02)
Auto-pause after 5 consecutive empty/timeout (`scoring.should_auto_pause`, `runner.selector_failures >=5` and `consecutive_empty_runs`). Resets on partial success. Experimental daily→weekly migration `0013` respects allowlist (`grants-gov`, etc.) and `connector_config.manual_frequency` override. Stale >30d flagged via health job.

### Observability (REQ-OBS-01)
`scraper/metrics.py` — in-process histogram (scrape_duration p50/p95/avg), counters (items_found, scrapes, errors), gauges (health_score). Emitted via `structlog` per source (`scrape_metrics`, `scraper_source_complete` with latency_ms) and exposed at `/metrics` alongside DB counts. Sentry spans fetch→parse→score via `SentryTracing` if configured.

### Indices (0014)
`ix_sources_enabled_tier_last_run`, `ix_sources_enabled_last_run`, `ix_source_runs_source_id_created_at`, `ix_opportunities_source_id` — sweep/scoring p95 <100ms.

## Migrations 0012-0014
Linear chain: `0012_fix_sena_allowed_domains` → `0013_reclassify_experimental_frequency` → `0014_scraper_pipeline_indices`. Reversible, indices drop on downgrade. Tested via `tests/test_migrations_chain.py`.

## Rollback
Set `SCRAPING_MAX_CONCURRENCY=1` (sequential), re-enable sync HEAD stub via flag. Indices reversible. Opportunities append-only.

## Config
`SCRAPING_MAX_CONCURRENCY=6`, `scraping_max_source_seconds=180`, `per_connector_timeout_seconds=180`, `LLM_PROVIDER=local|cloudflare|openai`.

## Reverse engineering de plataformas (REA + mitmproxy)

Para plataformas cuyo listado no es HTML servido (SPA/JSON/anti-bot) el conector se escribe **después** de descubrir el contrato del endpoint, no adivinando selectores. Herramientas instaladas fuera del proyecto: `mitmproxy 12.3.1` vía `pipx` (`~/.local/bin`) y `rea 6.7.0` en `~/.local/rea-cli` contra un Node aislado en `~/.local/rea-node` (REA exige Node ≥ 24.22.1 y el del harness es 22.x).

REA **no** lanza el navegador: sus comandos web se conectan a un CDP en loopback. El arranque está encapsulado:

```bash
scripts/rea-web.sh start     # Chromium headless con CDP en 127.0.0.1:9222
scripts/rea-web.sh status
scripts/rea-web.sh stop
```

Circuito completo:

```bash
# 1) captura de tráfico real (proxy en :8080, UI en :8081)
mitmweb
mitmdump -p 8080 -w sesion.mitm
mitmdump -nr sesion.mitm --set hardump=sesion.har   # HAR para REA

# 2) análisis con REA (wrapper para no exportar el Node 24 al PATH global)
rea() { PATH="$HOME/.local/rea-node/bin:$PATH" "$HOME/.local/rea-cli/bin/rea" "$@"; }
rea doctor --client pi --skill          # readiness acotada a lo que usamos
rea inspect-web-network-capture --help  # HAR / mitmproxy / SAZ sin refetchear
rea list-browser-targets http://127.0.0.1:9222
rea analyze-web-bundle https://ejemplo.org/programas
```

Límites que conviene tener presentes: `rea doctor` en modo `audit-wide` sale `healthy: false` porque audita también motores de binarios nativos (Hopper, Ghidra, IDA, JADX, Kuna) que acá no se usan; el veredicto que importa es el acotado (`--client pi --skill`). Los install scripts de `frida` quedaron sin ejecutar: solo afectan instrumentación dinámica de Android. `rea setup` reescribe la configuración MCP de los agentes y deja backups; se corrió solo para `pi`.

Criterio de acceso: antes de automatizar una fuente verificar `robots.txt`, términos y disponibilidad de API. Las fuentes con licencia institucional o login (Pivot-RP, GrantForward, Devex) no reciben conector.

## Cobertura de fechas — cómo se mide (2026-11-18)

El porcentaje acumulado (`close_date` sobre el total de oportunidades) es **engañoso** y no debe usarse para decidir: mezcla filas viejas que nunca se vuelven a enriquecer con filas nuevas. El enriquecimiento de detalle actúa sobre los **candidatos de la corrida**, así que una fila creada sin fecha queda sin fecha para siempre. Medir el acumulado y atribuirlo al enriquecimiento lleva a conclusiones falsas (pasó el 2026-11-18: 15 fechas en 150 filas "del piloto" que en realidad no se habían re-enriquecido).

**Métrica correcta**: filas **creadas en la ventana**, con y sin fecha, por fuente. Responde "¿el pipeline está extrayendo la fecha que la fuente publica?" en vez de "¿qué quedó acumulado?".

```sql
-- Creadas en la ventana (ajustar el intervalo)
select s.key,
       count(*) creadas,
       count(o.close_date) con_fecha,
       round(100.0 * count(o.close_date) / nullif(count(*), 0), 0) pct
from opportunities o
join sources s on s.id = o.source_id
where o.created_at > now() - interval '3 hours'
group by 1 having count(*) >= 3
order by creadas desc;
```

Interpretación:
- **pct alto** → el conector extrae la fecha del listado. `grantconnect-au` y `ungm-notices` están en 100%.
- **pct 0 con volumen** → la fuente no publica cierre en el listado; sólo el detalle podría tenerlo (`herox` es el caso testigo: su JSON sólo trae `days_left`).
- **pct intermedio** → el conector extrae en algunos formatos y no en otros: ahí está el trabajo de parser.

El acumulado sigue sirviendo como **contexto de producto** (cuántas convocatorias vigentes hay), no como indicador de salud del pipeline.
