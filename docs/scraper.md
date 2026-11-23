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

## Motores de fetch por fuente (curl_cffi)

Cada conector declara su motor con el atributo de clase `FETCH_ENGINE` (`app/connectors/common.py`: `FETCH_ENGINE_HTTPX` o `FETCH_ENGINE_CURL_CFFI`). El valor sólo es el **default**: `connector_config` lo puede sobrescribir por fuente con `fetch_engine` (`httpx`/`curl_cffi`) y `curl_impersonate` (perfil TLS, default `chrome`). Un valor desconocido cae al default con un `warning`, nunca tumba la fuente. En `__init__` el conector resuelve una sola vez `resolve_fetch_engine(...)` y pasa `engine=`/`impersonate=` a `fetch_httpx_text`; el resto del funnel (proxy, 429 + `Retry-After`, guard de host privado, fallback a Playwright) queda igual, porque `_curl_cffi_request` re-lanza los `>=400` como `httpx.HTTPStatusError`.

Evidencia medida el **2026-11-21** desde el host de producción, dos pasadas por perfil con GETs reales:

- **afdb** (`/en/about-us/corporate-procurement/procurement-notices/current-solicitations`): httpx → 403 "just a moment" (0 enlaces); curl_cffi `impersonate=chrome` → 200, 123.576 bytes y el parser del propio conector (`afdb.parse_html`) devuelve **18 candidatos, los 18 con `close_date`**. Sin slot de Playwright. Todos los perfiles funcionan.
- **british-academy** (`/funding/`): httpx → 403 Cloudflare; curl_cffi `chrome` → 200, 94.135 bytes, **6 candidatos** vía `british_academy.parse_html` (0 con `close_date`, igual que se espera del listado).
- **adb**: queda en **Playwright**. curl_cffi sí recibe 200 del listado real (con los params de SearchStax), pero las filas las pinta un widget JS de SearchStax: `is_challenge_page()==True` y `result_blocks()==0`. Cablearlo a curl_cffi sólo cambiaría un 403 por un HTML sin filas.
- **caf**: es un caso de **cadena de certificados**, no de fingerprint TLS. Se resuelve con `render_page_html(ignore_https_errors=True)` y no tiene nada que ver con el motor de fetch.

Ojo con los perfiles: la aceptación es por host y **deriva** en el tiempo. Medido: ADB acepta `chrome` y `safari17_0` pero rechaza `chrome110`–`chrome131`; british-academy rechaza `chrome110` y es intermitente en `chrome120`/`chrome124`. Por eso el perfil se fija por fuente (default `chrome`, ajustable por `connector_config.curl_impersonate`) en vez de heredar el default de la librería.

### Segunda medición (2026-11-22)

Primero desde el workstation y después **confirmada desde el host de producción**: los bytes servidos son idénticos, así que el `parse_html` medido en el workstation se transfiere exacto.

- **canada-research-calendar**: httpx `ReadTimeout` → curl_cffi `chrome` 200, 41.969 bytes, 66 filas y **59 candidatos (37 con cierre)**. Pasa a estático-first: el slot único de Playwright queda para el respaldo.
- **arc-australia**: httpx `ReadTimeout` → curl_cffi 200, 122.583 bytes, **10 rondas, las 10 con cierre**. Sigue `enabled: False` porque encenderla implica aceptar el bypass del WAF y robots.txt no es legible por máquina.
- **ncn-poland**: desde producción **httpx 200** (67.825 bytes) y curl_cffi 200; desde el workstation httpx 403 (Imperva) y curl_cffi 200. El WAF bloquea por reputación/fingerprint de IP, no por host: el default queda en httpx y `connector_config.fetch_engine = curl_cffi` es el escape.
- **era-learn** y **nwo**: 200 idéntico en ambos motores; no se tocan.
- **ted-search**: el API responde 200 JSON en ambos motores; no se toca.
- **fundsforngos**: 403 con challenge de Cloudflare en ambos motores y en `chrome`/`safari17_0`; necesita navegador stealth, no curl_cffi.

La dependencia `curl_cffi` (`>=0.17.0,<0.18`) está declarada en `pyproject.toml`/`requirements.txt` para que las imágenes la incluyan (el wheel manylinux trae libcurl: verificado en `python:3.12-slim`, sin cambios de Dockerfile). En runtime es **opcional**: sin el paquete el funnel degrada a httpx y deja `fetch_engine_unavailable_falling_back` en el log. Contrato pinneado en `apps/api/tests/test_fetch_engine_curl_cffi.py`.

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

## Reset de `dom_hash` después de un deploy

`_scrape_candidates` calcula `compute_listing_hash(page)` y salta el parse cuando
coincide con `source.dom_hash` (status `skipped`, sin costo). La contracara: un
cambio de conector o de selector **no se ejecuta** hasta que el listado cambie.
Medido en vivo (2026-11-22): el fix de ANII se saltó en la primera corrida hasta
limpiar el hash.

Después de desplegar un cambio de parser:

```bash
curl -X POST "$API/api/v1/admin/sources/reset-dom-hash?source_key=anii-uruguay" \
  -H "Authorization: Bearer $ADMIN_TOKEN"
# o todas: ?all=true
```

Resetea `dom_hash` y `selector_failures`; no despausa una fuente. El endpoint
devuelve `matched`/`reset`/`keys` y queda en el audit log.

## El `connector_config` del seed no se propaga solo

`seed_default_sources` sólo actualiza una fuente existente cuando no tiene dueño
(`organization_id IS NULL`) o cuando se pasa `force=True`. En producción las
fuentes están reclamadas por la organización, así que **un deploy no cambia la
configuración** de una fuente ya sembrada: el código nuevo corre con el
`connector_config` viejo de la fila.

Medido el 2026-11-23 con SDDE: el parser nuevo quedó desplegado y la corrida
siguió usando los selectores viejos (`found=48`, `dated=0`) hasta sincronizar la
fila; después dio `found=7`, `dated 0→3`.

Después de cambiar `connector_config` en el seed:

```bash
curl -X POST "$API/api/v1/admin/sources/reseed-defaults?force=true" \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

o un sync puntual de `sources.connector_config` para la fuente afectada. Un
cambio de **código** de un conector dedicado no necesita esto.

## Lectura del auditor de fuentes

El CLI `python -m app.audit.cli --mode history` (ver
`docs/source-audit-runbook.md`) usa las últimas 20 corridas y ahora:

- **no cuenta los `skipped` por DOM** como parse vacío (son saludables);
- distingue **"sin nuevas"** (parseó y descartó/actualizó) de **parser vacío**;
- no falla por un cap encolado en la cola T5 ni por la cuarentena censurada a 100;
- falla persistencia sólo con **3+ items fallidos** (1-2 son advertencia).

Un veredicto `pendiente` con muchos `skipped` significa que la fuente no cambió
en 20 corridas: no hay evidencia para juzgar extracción. Un parse forzado
periódico (ignorar `dom_hash` cada N días) es el siguiente paso operativo.

La corrida nocturna, además, limpia el `dom_hash` de **1/N fuentes habilitadas**
antes del sweep forzado (`settings.parse_refresh_days`, default 14; `0` lo apaga).
Cada fuente se parsea al menos una vez por ciclo, repartido por día (hash estable
del `source.id`), así un fix de parser no queda dormido y el auditor siempre
encuentra un tick parseado. El endpoint manual sirve para adelantar una fuente
puntual sin esperar su turno.
