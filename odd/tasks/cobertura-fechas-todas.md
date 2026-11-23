# Feature: cobertura de fechas de cierre en todas las fuentes

Objetivo: que toda fuente habilitada que **publique** una fecha de cierre la
persista en `close_date`, sin inventar fechas y sin romper lo ya cubierto.
Rama: `prod-produccion` · Runner: `apps/api/.venv-sys/bin/python -m pytest`.

## Specs

- **S1 — Dato explícito, no prosa.** La fecha sale de un campo de la fuente
  (ISO, etiqueta `Cierre:`/`Deadline:`, `datetime`, rango con semántica
  verificada). Un valor relativo explícito (`days_left`) se deriva a fecha de
  captura y se marca (`close-date-derived`); nunca se inventa desde texto
  ambiguo. Sin fecha publicada → `None` + `close-date-unknown`.
- **S2 — Test por fuente.** Cada fix lleva un test con markup/JSON real
  (fixture) que demuestra la fecha extraída y el caso sin fecha.
- **S3 — Medición en prod.** Cada fix se verifica con una corrida real del
  conector: candidatos, con fecha, y actualización de las filas existentes.
- **S4 — Sin regresión.** Las fuentes que ya tenían fecha conservan su
  cobertura; el parseo no cambia títulos/URLs existentes.
- **S6 — Reconciliación.** Una fila activa que su fuente no vio en las
  últimas 3 corridas exitosas consecutivas se **archiva** (nunca se borra).
  No cuentan las corridas `skipped` (DOM sin cambios) ni `failed`; una fila
  con `close_date` futura no se archiva por esta vía (sigue abierta por su
  propio dato). El archivo es reversible (`archived_at`).
- **S5 — Meta de cobertura.** ≥80% de las oportunidades **activas** de fuentes
  que publican fecha; 100% de las que publican fecha en el listado.

## Medición inicial (2026-11-23, activas sin `close_date`)

| Fuente | Activas sin fecha | Nota |
|---|---|---|
| novo-nordisk-grants | 145 | El JSON WP no trae deadline; la ficha sí ("17 November 2026") |
| anii-uruguay | 74 | Instrumentos permanentes sin plazo + 8 llamados con fecha |
| secihti-mexico-ciencias | 53 | Página de categoría; fecha en la ficha |
| herox | 51 | `days_left` relativo (164, 27, …) |
| unwomen-innovate | 45 | Verificar si sigue habilitada |
| sdde-bogota-convocatorias | 44 | Por inspeccionar |
| faperj-brasil | 43 | Por inspeccionar |
| fondo-emprender-sena | 42 | Por inspeccionar |
| lundbeck-foundation | 36 | Por inspeccionar |
| rhodes-scholarship | 31 | Probablemente no publica plazo |
| findeter-convocatorias | 27 | Por inspeccionar |
| anp-brasil | 27 | Por inspeccionar |
| dfg-grants | 25 | Por inspeccionar |
| macarthur-programs | 21 | Probablemente no publica plazo |
| canada-research-calendar | 21 (8 con fecha) | Mejorar formatos |
| secihti-mexico-becas-extranjero | 19 | Ficha |
| idrd-convocatorias | 18 | Por inspeccionar |
| knight-hennessy-scholars | 17 | Probablemente no publica plazo |
| usa-gov-challenges | 17 | Por inspeccionar |
| icetex-vigentes | 17 | Por inspeccionar |
| horizon-europe-sedia | 17 | Ficha |
| erc-grants | 16 | Ficha |
| mitacs-programs | 16 | Ficha |
| nsf-funding-rss | 15 | RSS sin deadline |
| unitar-courses | 14 | Por inspeccionar |

## Tasks

| ID | Fuente/grupo | Estado | Evidencia |
|---|---|---|---|
| T0 | Rotación del pilot de detalle (10/run con seed diaria) para que todas las candidatas tengan turno | **hecho** | `_rotating_slice` + tests; cap 10 |
| T1 | herox: derivar `days_left` → fecha + topic `close-date-derived` | **hecho** | 12/54 con fecha derivada; 42 sin plazo publicado (ficha sin deadline). Drain: 48 updated, dated 0→12 |
| T2 | novo-nordisk: ya cubierto por el extractor E19 (`extract_novo_detail_fields`) + rotación; verificar cobertura en corridas | en curso | 145 → 10/run (~15 días) |
| T3 | secihti-mexico-ciencias: ya en el pilot E14; la rotación ahora recorre las 53 | en curso | 10/run |
| T3b | secihti-mexico-becas-extranjero: ya cubierto por el test de tarjeta (`test_date_coverage_fixes.py`); 10/10 tarjetas del listado actual traen `Cierre:` | **hecho** | sin cambio de código |
| T4 | anii: **ya resuelto** por `AniiUruguayConnector` (ventana `27.10.2026 - 16.12.2026`, extremo derecho) + 9 tests en `test_date_coverage_round2.py` | **hecho** | las 74 activas incluyen instrumentos permanentes sin plazo; 9 son los llamados abiertos con fecha |
| T5 | sdde (parser row-first + labels + `date_within_container`), fondo (ya en pilot E20), idrd/icetex/findeter (sin fecha o bloqueadas) | **hecho** | prod: run `found=7`, dated 0→3 (futuras); 41 activas vienen del listado histórico (reconciliación, no parser); idrd/icetex/findeter sin fecha legible |
| T6 | inspección: faperj/lundbeck/secihti ya tienen tests propios; **anp, dfg, climateworks, macarthur, knight-hennessy, idrd, usa-gov son páginas de navegación/portada**, no listados de convocatorias con plazo | **hecho (diagnóstico)** | ver L9 |
| T7 | fichas/API: `erc-calls` (F&T) hoy da 0 abiertas — no hay llamados ERC abiertos en 2026-11 (verificado en la API); `erc-grants` es el listado de navegación heredado; horizon/msca/creative usan el mismo conector F&T | **hecho (diagnóstico)** | ver L10 |
| T8 | cerrar como "sin plazo publicado": unwomen (sin ninguna fecha), rhodes/macarthur/knight-hennessy (páginas de programa) | **hecho (clasificación)** | no se inventa fecha; quedan `close-date-unknown` |
| T9 | reconciliación de filas no vistas: archivar (nunca borrar) una oportunidad activa ausente en 3 corridas exitosas consecutivas de su fuente; nunca archivar por esta vía una fila con `close_date` futura; `skipped`/`failed` no cuentan | **hecho** | `app/scraper/reconcile.py` + hook en runner + 6 tests; verificado en prod: SDDE 41 filas archivadas |

## Log

- **L1 (2026-11-23, usuario):** «sigue con fechas hasta abarcar todas las fuentes»
- L2: medición inicial por fuente (tabla). El universo de 45 "sin nuevas" ya no
  incluye roturas: el trabajo es de extracción de fecha.
- L3: T1 implementado y testeado (herox).
- L4: T0 rotación del pilot implementada: antes se enriquecían siempre las mismas 5; ahora cada corrida avanza 5 sobre las faltantes. Beneficia a secihti-mexico-ciencias (53 sin fecha) y a cualquier piloto futuro (novo).
- L5: T1 verificado en prod (imagen 1cae07e1bfc5). HeroX: 54 activas, 12 con fecha derivada de days_left. Las 42 restantes no publican plazo ni en el listado ni en la ficha (verificado en GEMS: 110 KB sin fecha); quedan con close-date-unknown. No es un hueco del parser.
- L6: el pilot ya tenía extractores por host para novo (E19) y secihti (E14); el problema era la ventana fija de 5. La rotación (ahora 10/run) los hace avanzar sobre todas las faltantes. No se duplicó extractor.
- L7: T5. SDDE: selector row-first + labels nuevas + `date_within_container` (evita que una fila sin año tome la fecha de una hermana). 43/50 filas parsean cierre, todas pasadas: las 44 activas viejas requieren limpieza (archivar/actualizar) aparte. Fondo Emprender ya estaba en el pilot E20. IDRD no publica fecha en el listado; ICETEX la carga con JS; Findeter devuelve captcha Radware en la ficha. Sin acción de parser para esos tres.
- L8: **el `connector_config` del seed NO se propaga solo a producción.** `seed_default_sources` sólo actualiza fuentes sin dueño (o con `force`), así que un deploy no cambia la config de una fuente ya reclamada por la org. El fix de SDDE quedó activo sólo tras sincronizar la fila (`sources.connector_config`) en prod. Todo cambio de config de fuente debe sincronizarse explícitamente (admin `POST /admin/sources/reseed-defaults?force=true` o sync directo).
- L9: T6. Con datos de prod, los conteos altos de "sin fecha" de varios sources son filas de navegación: `dfg-grants` (programas sin plazo, links del menú), `anp-brasil` (portal gov.br, títulos tipo "GOV.BR"), `climateworks-programs` (páginas de programa), `macarthur-programs` (Programs/Big Bets), `knight-hennessy-scholars` (páginas de admisión), `idrd-convocatorias` (avisos y PDFs de licitación), `usa-gov-challenges` (sin fechas). No hay fecha que extraer; el problema es que el listado no es de convocatorias.
- L10: T7. `erc-calls` (API F&T, ya sembrado) es el conector correcto y hoy devuelve 0 abiertas: la API sólo tiene llamados ERC cerrados (status 31094503) — no hay convocatoria ERC abierta en 2026-11. `erc-grants` (16 filas) es el listado de navegación heredado del portal ERC; `horizon/msca/creative` usan el mismo conector F&T.
- L11: T4/T3b. ANII y secihti-becas ya estaban resueltos (conector dedicado + tests de `test_date_coverage_round2.py` / `test_date_coverage_fixes.py`). Antes de implementar se debe buscar el `source_key` en `app/connectors/` y en `tests/`; hoy dos fixes propuestos resultaron redundantes.
- L12: verificación en prod (imagen `172340b9c735`): SDDE run `status=success found=7 updated=7`, `dated 0→3` (3 con fecha futura). Las 41 restantes no aparecen en el listado actual: son filas históricas que la reconciliación debe archivar, no un hueco del parser.
- L13 (decisión del usuario, 2026-11-23): **retirar** las 9 fuentes de navegación. En prod se deshabilitaron y se archivaron sus 186 filas activas (backup en `~/backups/retired_sources_20261123.json` del servidor). El catálogo pasa de 33.4 % a **36.3 %** de activas con fecha (2106 activas, 764 con fecha). Las 42 fuentes deshabilitadas quedan centralizadas en `DISABLED_SOURCE_KEYS` con un test guardián; eso además arregló 16 tests de catálogo que ya estaban en rojo.
- L14: pendiente estructural: no hay reconciliación de filas no vistas. Una convocatoria que sale del listado sin `close_date` queda activa para siempre. Es la causa de las 41 filas SDDE y de parte del ruido residual.
- L15: T9 implementado (decisión del usuario: 3 corridas). `archive_unseen_opportunities` toma el `started_at` de la tercera corrida exitosa más reciente como corte y archiva las activas con `last_seen_at` anterior; no toca filas con `close_date` futura; `skipped`/`failed` no cuentan. Hook en el runner sólo con `status=success`, y un fallo ahí se loguea sin tumbar la corrida. Verificación en prod (imagen `fb5686369caf`): SDDE pasó de 41 activas a 0 tras la tercera corrida con el parser nuevo; el log trae `reconciliation archived unseen rows archived=41`, y la corrida siguiente archivó 0 (idempotente). De esas 48 archivadas hoy, 7 fueron por vigencia (tenían fecha pasada) y 41 por reconciliación. Global: 2074 activas, 773 con fecha (**37.3 %**).
