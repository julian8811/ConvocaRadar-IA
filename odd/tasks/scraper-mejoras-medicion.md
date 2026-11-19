# Scraper: medir y corregir el embudo de captura

Rama: por definir · Runner: `pytest` (local, `DATABASE_URL=sqlite:///./test_convocaradar.db`)
Estrategia de entrega: `ask-on-risk` (default)

## Specs

- **S1** — Política `sin_fecha`: adoptar la recomendación del auditor. Una convocatoria sin
  `close_date` parseable **no se descarta**: se acepta como "no verificada" (`confidence` baja,
  separada de las verificadas en la UI) y entra a cola de revisión. *Origen: usuario, "1. realiza
  tú recomendación."*
- **S2** — Retención: **nunca borrar oportunidades**. Marcarlas `archived`. Purgar solo duplicados
  exactos. *Origen: usuario, "3. Exacto realiza esto."*
- **S3** — Adoptar el resto del backlog priorizado, en el orden propuesto (4 métrica → archivo
  crudo → cap/cola → fuentes → revisiones → GET condicional → alertas). *Origen: usuario, "la idea
  es adoptar todo lo que me recomiendes para mejorar los scrappers o el flujo de trabajo"*
- **S4** — Baseline medido (30 días, prod): 8.845 corridas; 5.687 skips por fingerprint; 24.249
  candidatos validados; 10.143 descartados por cap (42%); 12.840 mergeados; 825 fallidos; **97
  filas nuevas reales**; catálogo 209. Cuarentena: `duplicado` 12.607, `sin_fecha` 6.266,
  `ruido` 3.920, `error` 694, `url_muerta` 615, `validacion` 132.
- **S5** — Clasificación de las 202 fuentes habilitadas: 63 productivas, 56 pierden por cap,
  45 rechazan por `sin_fecha`, 17 solo duplicados (sanas), 17 secas, 4 ruido, 0 parkeadas.

## Tasks

| ID | Tarea | Specs | Ruta | Estado |
|----|-------|-------|------|--------|
| T1 | `items_created` cuenta filas distintas, no candidatos (sobreconteo 5,9×) | S4 | inline | hecho |
| T2 | `sin_fecha`: aceptar como no verificada + cola de revisión | S1 | por definir | pendiente |
| T3 | Retención: `expiry`/purges archivan en vez de borrar | S2 | por definir | pendiente |
| T4 | Archivo crudo inmutable en MinIO (`raw/{source}/{fecha}/{hash}.html`, 90d) | S3 | por definir | pendiente |
| T5 | Quitar `PERSIST_MAX_ITEMS_PER_RUN` + cola de pendientes durable | S3 | inline | **desplegado en prod** (0024) |
| T6 | Parqueo de fuentes sin yield con criterio documentado | S5 | por definir | **decisión de producto pendiente** |
| T7 | `opportunity_revisions` + eventos de enmienda | S1 | por definir | pendiente |
| T8 | GET condicional + fingerprint por ítem | S3 | por definir | pendiente |
| T9 | Alerta de deriva de rendimiento (100 → 3, no solo 0) | S3 | por definir | pendiente |

## Log

- **L1** — *"audita el proceso de los scrapers, de cara a mejorarlos, contrastalos con procesos
  profesionales de captura de convocatorias para mirar qué posibilidad hay de mejora"*
- **L2** — *"Midelo, la idea es adoptar todo lo que me recomiendes para mejorar los scrappers o el
  flujo de trabajo"*
- **L3** — *"1. realiza tú recomendación. 2. 139 fuentes muertas de 202? . 3. Exacto realiza esto."*
- **L4** — Medición de las 139: 101 son fuentes vivas silenciadas por política propia (56 cap,
  45 `sin_fecha`), 17 sanas sin novedad, 17 secas, 4 ruido. Parquear sin corregir antes sería
  condenar fuentes por un defecto nuestro. T6 queda bloqueada hasta corregir T2/T5.
- **L5** — T1 implementada: `seen_row_ids` en `_persist_opportunities`. Un candidato que colapsa
  sobre una fila creada en la misma corrida cuenta como `updated`, no como `created`.
  Evidencia: `tests/test_persist_created_metric.py` (3 casos) RED→GREEN; 15 tests vecinos de
  persistencia siguen pasando. Verificación aislada con `--noconftest` porque el FastAPI local
  (sistema) es más nuevo que el pinneado y `conftest.py` no importa `app.main`.
- **L6** — Bloqueante detectado para T3: `OpportunityStatus.archived` existe en el enum pero
  **ningún listado lo filtra** (`services/search.py:90` solo distingue `open`). Cambiar el hard
  delete por `status='archived'` a ciegas deja las filas visibles en la UI. T3 requiere:
  filtro de `archived` en search/dashboard, `archived_at`, y recién entonces cambiar los purges.
- **L7** — T5 implementada (código, sin migrar en prod). `app/scraper/pending.py` con
  `enqueue_pending`/`drain_pending`; modelo `PendingOpportunity`; migración
  `0019_pending_opportunities` (head único verificado, 19 revisiones, sin referencias rotas).
  `_persist_opportunities` encola el excedente de cap y de timebox en vez de descartarlo; el log
  `persist capped` conserva `items_skipped` y suma `items_queued`. `run_source_inline` drena
  FIFO (50 filas, 60 s) **antes** del fetch para que el backlog no muera de hambre. Cola acotada a
  5000/fuente; tras 3 intentos el ítem se aparca como `failed`. Balance medido: ~16 excedentes por
  corrida capada contra 50 drenados ⇒ crecimiento negativo.
  Evidencia: `tests/test_pending_queue.py` (4 casos) y 48 tests de la familia scraper en verde.
  Despliegue pendiente: `alembic upgrade head` (Makefile `make migrate`).
- **L8** — Deploy abortado y reencauzado. Al inspeccionar producción se descubrió que el server
  corre la rama `server/observatorio-production-prebasepath-20260909`, **584 commits adelante de
  `origin/main`**, con migraciones 0019–0023 que no existen en el linaje local. El linaje local
  (`feature/ops-prod-hardening`) además carece de `vigencia_reject_reason`: desplegarlo habría
  borrado una política de producción. Decisión del usuario: opción A (portar el patch a la base de
  producción). Hecho: patch aplicado sobre `runner.py`/`models.py` de producción, migración
  renumerada a **`0024_pending_opportunities`** (`down_revision = 0023_disable_zero_yield_sources`),
  backup previo (`backups/pre-0024-20261113T135211Z.sql`, 38 MB + copias `.bak-pre-t5-*`), build de
  `api`/`worker`, **7 tests pasando dentro de la imagen de producción** (con `VIGENCIA True` como
  chequeo de no-regresión), `alembic upgrade head` aplicado (DB en `0024`, tabla con 2 índices y FKs),
  y recreación de `api`+`worker` (ambos `healthy`, health interno 200, cero errores).
  Cola vacía y en espera: `periodic_sweep_complete due=0`, sin scrapes en los 5 min posteriores, así
  que la confirmación end-to-end (`pending enqueued`/`drained`) queda para el próximo ciclo con una
  fuente capada.
  **Riesgo abierto:** el árbol en `/srv/apps/convocaradar` quedó con cambios sin commitear
  (`M models.py`, `M runner.py`, `?? pending.py`, `?? 0024_*`). Es exactamente el patrón que produjo
  la divergencia de 584 commits: hay que commitear en la rama de producción y empujarla a un remoto.
- **L9** — Cerrado el riesgo de L8 en lo que respecta a versionado local: commit **`4932202`** en la
  rama de producción del server (`feat(scraper): cola durable de excedentes de persistencia (T5)`,
  6 archivos, +590). Sin push. La copia local se revirtió para que no existan dos T5 competidores:
  `models.py` y `runner.py` volvieron a HEAD y se borraron `pending.py`,
  `0019_pending_opportunities.py` y los dos tests (respaldo en `/tmp/opencode/`). Queda pendiente
  empujar la rama de producción a un remoto: 584 commits viven solo en el disco de la VM.
- **L10** — T5 validado **end-to-end en producción**. Con `novo-nordisk-grants` (salta por
  fingerprint) se limpió `dom_hash`, se regeneró idéntico, y se forzó `PERSIST_MAX_ITEMS_PER_RUN=1`
  **solo en el proceso de prueba**: corrida 1 → `CAP: persistidos=1 skipped=1 queued=1`, cola=1;
  corrida 2 → `DRAIN: updated=1`, cola=0. Idempotencia verificada: el ítem drenado se mergeó en vez
  de duplicar. Rastro en la tabla: 1 fila `count_cap/done`. `git revert 4932202` es el rollback.
  **Hallazgo mayor:** en esa misma corrida `parsed=140, vigencia_rejected=137 (98%), ruido=1,
  normalizados=2`. El gate de vigencia (política T2 del 18-10) es hoy el principal destructor de
  yield de esa fuente, muy por encima del cap. Confirma que T2 es la palanca #1.
  Efecto colateral aceptado: la validación creó 2 oportunidades reales (catálogo 209 → 211).
- **L11** — T2 desplegado tras autorización explícita ("revierte el gate"). Commit **`8691845`**.
  Alcance: se revierte solo el rechazo por fecha **ausente/no interpretable**; las fechas
  **vencidas siguen rechazándose** (ingerir cerradas sería cambiar un problema por otro). Las
  aceptadas sin fecha quedan con `confidence_score <= 0.3` (`UNVERIFIED_CONFIDENCE`), sin cambio de
  schema. Las fechas no interpretables ahora se tratan como ausentes: antes `str < date` levantaba
  `TypeError` (lo detectó el test RED).
  Evidencia en la misma fuente, cap real de 50: `parsed=140, vigencia_rejected=137→2,
  unverified=135, normalizados=2→137 (68x)`. Corrida 1: persistidos 50, **encolados 87**.
  Corrida 2: **drenados 50**, quedan 37. Catálogo 211 → **309** (+98); 95 filas con confianza baja.
  Tests: `tests/test_vigencia_policy.py` (5) + `test_pending_queue` (4) = 9 verdes en la imagen.
  **Hueco nuevo detectado:** una fuente `auto_paused` no drena su backlog (novo-nordisk quedó con 37
  pendientes y el scheduler no la corre). Propuesta T5b: permitir una corrida cuando
  `pending_opportunities > 0`, aunque la fuente esté parkeada.
- **L12** — T5b implementado y desplegado (commit **`0aeaa42`**). En vez de despertar la fuente
  (que gastaría un scrape inútil), el sweep abre un barrido propio: `drain_backlog_sources` drena
  hasta 5 fuentes por ciclo, empezando por el backlog más viejo, sin reactivar ni scrapear. El
  session de la cola usa el mismo `db` del sweep y commitea al final.
  Verificado en prod: `pendientes 37 → 0 (created=37)`, `auto_paused` intacto en `True`.
  Tests: `tests/test_pending_backlog.py` (3). Total de la familia: **12 verdes**.
  Catálogo acumulado: **209 → 346** (+137, +65%) desde el inicio del trabajo, todo por revertir el
  gate y drenar la cola de una sola fuente.
- **L13** — Despertar controlado de la flota (commit `c9391c0`, `scripts/reactivate_policy_suppressed_sources.py`).
  Antes: 202/202 fuentes `auto_paused`, `due=0`, 0 corridas (el monitor no capturaba nada).
  Causa raíz: el gate de vigencia dejaba `opportunities=0`, `_finalize_run` lo contaba como
  `selector_failures`, a las 5 corridas auto-pausaba y `0023` la parkeaba (medido: 201/202 con
  `selector_failures>=5`).
  Criterio aplicado: `auto_paused AND coalesce(last_item_count,0) > 0` → **190 reactivadas**
  (parsean candidatos, cero por política); **12 quedan parkeadas** (`last_item_count=0`, secas).
  Backup: `backups/reactivation-20261113T154238Z.json` (51K, 190 entradas). Dry-run por defecto.
  Verificado post-apply: `pausadas=12, activas=190, debidas_ahora=189, parkeadas_zero_yield=12`.
  El sweep corre cada 1800 s; el siguiente ciclo (≈15:56 UTC) arranca las 189.
  Nota operativa: el primer intento aplicó pero la salida se perdió por redirección; el backup se
  recuperó de `/tmp/react_out.txt` y quedó persistido. El estado de datos es correcto.


## Plan de pendientes (2026-11-13)

Estado al escribir el plan: catálogo 721, 496 sin `close_date` (69%), 436 con
`confidence <= 0.3` (60%), cola 78/88, 12 fuentes pausadas / 190 activas,
183 corridas por hora, DB 151 MB, disco 36/57 GB.

### Bloque 0 — riesgo estructural (requiere decisión del usuario)

| ID | Pendiente | Análisis | Depende |
|----|-----------|----------|---------|
| U1 | Push de la rama de producción | 589 commits (584 previos + 6 de hoy) viven solo en el disco de la VM. Es el mayor riesgo: si se pierde la VM, se pierde el código en producción | decisión de remoto |
| U2 | Sincronizar o retirar `feature/ops-prod-hardening` | El repo local no tiene ninguno de los 6 commits; trabajar ahí despliega un linaje sin el gate revertido | U1 o bundle del server |
| U3 | Higiene del árbol del server | 21 entradas sucias preexistentes junto a código productivo | decisión sobre `.bak`/`calib.sh` |

### Bloque A — salud del pipeline (sin decisiones de producto)

| ID | Pendiente | Análisis | Estado |
|----|-----------|----------|--------|
| A1 | Contadores de salud miden falla estructural | `selector_failures` contaba cualquier corrida con 0 resultados; `consecutive_empty_runs` contaba también los ticks con fingerprint idéntico. Fue el mecanismo que apagó 202/202 fuentes | **hecho** (`65555c2`) |
| A2 | Cuarentena sin tope para conteo | `QUARANTINE_CAP_PER_RUN=100` ocultaba 137 rechazos como 99 (-27%). Ahora hay `Counter` por fase y entrada `quarantine totals` con el agregado real | **hecho** (`cc59061`) |
| A3 | Alerta del verificador diario | Escribe `reports/ALERTA-flota-*.txt` y sale con código 2 en FAIL; umbrales `MIN_SOURCES`/`MIN_RUNS` parametrizables | **hecho** (`aa90d5f`) |
| A4 | Muestreo de calidad post-T2 | 496 sin fecha: 136 (28%) de `novo-nordisk-grants`, cuya API WP **no expone plazos** (acf/meta vacíos) → no es bug del parser. Muestra de títulos: mayoría son convocatorias reales; minoría ruido («Informe de evaluación definitivo», «CLASCO») | **hecho** (análisis) |

### Bloque B — datos y retención

| ID | Pendiente | Análisis | Depende |
|----|-----------|----------|---------|
| B1 | T3 retención sin hard delete | Migración `0025` (`archived_at` + índice), `expiry.purge_expired_opportunities` **archiva** en vez de borrar, y `build_opportunity_query` excluye `archived` salvo pedido explícito. B1b (`4f42aa7`): `scripts/purge_undated_opportunities.py` también archiva; correrlo con `--apply` ya no destruye las 496 sin fecha | **hecho** (`453dcc6` + `4f42aa7`) |
| B2 | T4 archivo crudo en MinIO | `raw_archive.py` escribe tripleta `raw.<html|json>` + `texto.txt` + `meta.json` bajo `raw/<source>/<YYYY-MM>/<sha8>/`; el runner archiva solo cuando el listado cambió, con techo 8MB y best-effort. Verificado con escritura real en MinIO. B2b (`c9088f5`): poda semanal a 90 días por `LastModified`, dry-run por defecto, backup JSON y cron `0 4 * * 0` | **hecho** (`979daae` + `c9088f5`) |
| B3 | T7 revisiones y enmiendas | Migración `0026` + `opportunity_revisions`; `close_date`/`open_date` se aplican si cambian y el antes/después queda registrado. `db` quedó como parámetro opcional al final para no romper 15 llamadas existentes | **hecho** (`a1966df`) |

### Bloque C — eficiencia y detección

| ID | Pendiente | Análisis | Depende |
|----|-----------|----------|---------|
| C1 | T9 alerta de deriva | Base = mediana de `items_found` (últimas 10 corridas con ítems, mínimo 3); alerta al perder ≥80%, con `baseline`/`current`/`drop_pct` en `run.logs` + alerta best-effort. El test RED cazó un bug de coma flotante en el borde del 80% | **hecho** (`479b6b9`) |
| C2 | T8 GET condicional + fingerprint por ítem | 64% de corridas se saltan por hash de página completa; el detalle no se refresca, así que una prórroga sin cambio de listado es invisible | B3 |
| C3 | T6 scoring C1-C7 | `scripts/classify_sources.py`: clasifica las 202 en `mantener` (178), `reparar` (6), `pausada_revisar` (6), `sin_evidencia` (12). Solo propone; cron mensual. **C2 queda fuera de alcance**: 42 conectores fetchean con httpx y no hay señal de 304 end-to-end; un 304 vacío reabriría el bug de contadores de salud | **hecho** (`b841239`); C2 diferido |

### Bloque D — producto (requiere decisión de diseño)

| ID | Pendiente | Análisis | Depende |
|----|-----------|----------|---------|
| D1 | Separar verificadas de candidatas en API/UI | `verified_only` en la API (`close_date not null` + `confidence > 0.3`), toggle «Solo verificadas» ON por defecto y badge «Sin verificar». Medido: 867 totales, 231 con fecha, **225 verificadas (26%)** | **hecho** (`4bea294`) |

### Orden propuesto

U1 → U2 → U3 (riesgo) · A2 → A3 → A4 (salud) · B1 → B2 → B3 (datos) ·
C1 → C2 → C3 · D1 cuando haya decisión de UX.
