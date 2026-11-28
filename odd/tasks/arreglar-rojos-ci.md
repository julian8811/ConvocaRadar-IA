# Arreglar los rojos del CI

Objetivo: dejar el PR #63 (`prod-produccion` → `main`) con el job `test` en verde, sin debilitar ni reescribir tests para que pasen.

## Specs

- **S1** — El usuario pidió: "arreglar los rojos primero", antes de mergear el PR #63.
- **S2** — Un test rojo se arregla corrigiendo el código de producción, o el test **si el test está objetivamente equivocado** (ruta mal resuelta, fixture que pisa la cookie, `yaml.safe_load` que no puede parsear un tag de Compose). Prohibido: relajar una aserción, borrar un test, o marcarlo `skip`/`xfail` para que pase.
- **S3** — Cada cluster se verifica corriendo **su archivo de test** con `apps/api/.venv-sys/bin/python -m pytest <archivo> -q`. Verde significa 0 fallos.
- **S4** — La suite completa **no es determinista** (misma base SQLite compartida, artefactos de corridas previas). Los números solo son comparables en worktree limpio. No usar la suite completa como criterio de verde por cluster.
- **S5** — Una suite que es especificación de una feature **no implementada** se implementa (como PR2), no se desactiva.
- **S6** — No tocar `docker-compose.server.yml` (es lo desplegado en producción), ni el `minio/minio` image tag: el fallo de `docker` y `server-smoke` es `pull access denied` del runner, externo al repo.

## Tasks

| ID | Cluster | Tests | Estado |
|---|---|---|---|
| T1 | `test_prod_overlay_pr2.py` — overlay `docker-compose.prod.yml` (spec PR2) | 13 | hecho — 31/31 |
| T2 | `test_candidate_field_passthrough.py` — el candidato rico no sobrevive a los filtros de ruido/validación | 8 | abierto |
| T3 | `test_enriquecimiento_gate.py` + `test_e4_enrichment_round2.py` + `test_enrichment.py` + `test_e14_enrichment_batch4.py` | 8 | abierto |
| T4 | `test_api.py` | 5 | abierto |
| T5 | `test_0019_canonical_source_urls.py` | 4 | abierto |
| T6 | `test_source_run_conflict.py` | 3 | abierto |
| T7 | `test_scraper_module.py` — dom_hash, selector failures, auto-pause | 3 | abierto |
| T8 | `test_expiry_sweep.py` | 3 | abierto |
| T9 | `test_marca_colmayor.py` | 3 | abierto |
| T10 | `test_informe_sectores.py` | 3 | abierto |
| T11 | `test_vigencia_gate.py` | 2 | abierto |
| T12 | `test_seed_unwomen_disable.py` | 2 | hecho — 3/3 |
| T13 | `test_migrations_chain.py` | 2 | hecho — 6/6 |
| T14 | `test_wordpress_detail_enrichment.py`, `test_services_split.py`, `test_persist_budget.py`, `test_grants_gov_forecast.py` | 4 | abierto |

## Log

**L1** — "arreglar los rojos primero"

**L2** — Lista autoritativa de rojos, obtenida del job `test` del run 46177818943 en `origin/prod-produccion@d03e1e9f`: 71 fallos únicos. Guardada en `/tmp/ci-reds.txt`.

**L3** — `docker` y `server-smoke` fallan con `pull access denied for minio/minio:RELEASE.2025-04-22T22-12-26Z`. El servidor de producción usa y bajó esa imagen, así que el tag existía: es un problema del runner, no del repo. Fuera de alcance por S6.
