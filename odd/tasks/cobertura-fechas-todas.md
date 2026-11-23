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
| T4 | anii: separar llamados con plazo de instrumentos permanentes; marcar los sin plazo | pendiente | 8 con fecha / 74 activas |
| T5 | sdde (parser row-first + labels + `date_within_container`), fondo (ya en pilot E20), idrd/icetex/findeter (sin fecha o bloqueadas) | **hecho** | sdde 43/50 parsean (pasadas; limpiar 44 viejas); idrd 0 fechas en listado; icetex JS; findeter Radware captcha |
| T6 | inspeccionar y arreglar: faperj, anp, lundbeck, dfg, usa-gov-challenges, unitar | pendiente | — |
| T7 | fichas con fecha: horizon-europe, erc, mitacs, nsf, canada (formatos) | pendiente | — |
| T8 | cerrar como "sin plazo publicado" (no action): rhodes, macarthur, knight-hennessy | pendiente | verificar |

## Log

- **L1 (2026-11-23, usuario):** «sigue con fechas hasta abarcar todas las fuentes»
- L2: medición inicial por fuente (tabla). El universo de 45 "sin nuevas" ya no
  incluye roturas: el trabajo es de extracción de fecha.
- L3: T1 implementado y testeado (herox).
- L4: T0 rotación del pilot implementada: antes se enriquecían siempre las mismas 5; ahora cada corrida avanza 5 sobre las faltantes. Beneficia a secihti-mexico-ciencias (53 sin fecha) y a cualquier piloto futuro (novo).
- L5: T1 verificado en prod (imagen 1cae07e1bfc5). HeroX: 54 activas, 12 con fecha derivada de days_left. Las 42 restantes no publican plazo ni en el listado ni en la ficha (verificado en GEMS: 110 KB sin fecha); quedan con close-date-unknown. No es un hueco del parser.
- L6: el pilot ya tenía extractores por host para novo (E19) y secihti (E14); el problema era la ventana fija de 5. La rotación (ahora 10/run) los hace avanzar sobre todas las faltantes. No se duplicó extractor.
- L7: T5. SDDE: selector row-first + labels nuevas + `date_within_container` (evita que una fila sin año tome la fecha de una hermana). 43/50 filas parsean cierre, todas pasadas: las 44 activas viejas requieren limpieza (archivar/actualizar) aparte. Fondo Emprender ya estaba en el pilot E20. IDRD no publica fecha en el listado; ICETEX la carga con JS; Findeter devuelve captcha Radware en la ficha. Sin acción de parser para esos tres.
