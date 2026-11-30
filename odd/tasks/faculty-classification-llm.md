# Faculty classification: LLM for everything, matches as suggestions

Feature: replace the noise-based cosine gate with LLM classification of every opportunity, and stop presenting unverified faculty assignments as fact.

## Specs

S1. Los mails y boletines semanales sólo salen con matches confirmados.

S2. Marcar los 2.331 matches existentes como "sugerencia" y dejar que el nuevo clasificador los re-derive en background.

S3. El clasificador debe usar el LLM para todas las convocatorias, no sólo para las que pasan el gate por coseno. La similitud por coseno se guarda como señal, no como condición de entrada.

S4. Un match nace como `suggested`. Sólo `confirmed` cuenta como clasificación para cualquier consumidor que actúe sobre él (alertas, boletines, elegibilidad, brief ejecutivo).

S5. Motivo: en producción `EMBEDDING_MODEL` está vacío y el gateway degrada a `local-hash-embeddings-v2`. El coseno resultante es ruido: 1.767 de 2.331 matches (76 %) caen en la banda [0,5–0,6) con umbral 0,52, y tres convocatorias sin relación obtienen exactamente 0,520 contra el mismo axis. Un solo axis absorbe 1.212 matches (52 %).

## Tasks

| ID | Task | Specs | Route | Commit |
|----|------|-------|-------|--------|
| T1 | Columna `status` en `opportunity_axis_matches` (`suggested`/`confirmed`/`rejected`), migración y backfill de las filas existentes a `suggested` | S2, S4 | writer | pendiente |
| T2 | Matching: con LLM habilitado, clasificar toda convocatoria (sin gate por coseno); el veredicto del LLM decide la facultad; el coseno se guarda como señal; los matches se crean `suggested` | S3, S4 | writer | pendiente |
| T3 | Consumidores: alertas, boletines semanales, elegibilidad y brief sólo con `confirmed`; dashboard/matriz/búsqueda distinguen sugerencia de confirmado | S1, S4 | writer | pendiente |
| T4 | API: confirmar y rechazar un match (`POST /opportunities/{id}/matches/{match_id}/confirm|reject`) | S4 | writer | pendiente |
| T5 | Backfill en background: clasificar el catálogo por lotes con control de cuota y reanudable | S2 | writer | pendiente |
| T6 | UI: badge de sugerencia y acciones confirmar/rechazar en el workspace de la convocatoria | S4 | writer | pendiente |
| T7 | Tests: reescribir `test_llm_gating_only_if_cosine_ge_threshold`, cubrir status, consumidores filtrados y confirmar/rechazar | todas | writer | pendiente |

## Log

L1 (usuario, literal): "Estamos totalmente seguros que la clasificación de las convocatorias por facultad si es totalmente seguro? porque veo convocatorias que nada que ver con las facultades"

L2 (usuario, decisión): mails y boletines → "Solo con matches confirmados".

L3 (usuario, decisión): backlog → "Marcar como sugerencia y recalcular".

L4 (usuario, decisión de enfoque): "B+C: LLM para todo + sugerencias".

L5 (evidencia, producción 2026-11-30): 2.331 matches, 0 verificados a mano; 1.767 en [0,5–0,6); 1.840 (79 %) sin score de LLM; coseno promedio 0,562; axis `20cb658e…` con 1.212 matches; `EMBEDDING_MODEL` vacío → `local-hash-embeddings-v2`.
