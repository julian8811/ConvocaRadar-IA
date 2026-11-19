# Estado y plan — ConvocaRadar (2026-11-18)

Documento de orden. Existe porque el trabajo se abrió en demasiados frentes a la vez y se perdió la secuencia. Regla central: **no se abre un frente nuevo hasta cerrar el actual**.

## 1. Estado de producción (verificado)

| Métrica | Valor |
|---|---|
| Fuentes en catálogo | **269** |
| Fuentes habilitadas | **251** |
| Oportunidades | **1665** |
| Con fecha de cierre (acumulado) | 673 (**40,4%**) |
| Con URL oficial | 1478 |
| Vigentes hoy | **473** |
| Presupuesto por fuente | 240 s |
| Pilotos de enriquecimiento | 19 |

## 2. Los cinco frentes

### A. Integración de fuentes (el pedido original)
| Grupo | Nuevos | Estado |
|---|---|---|
| Directorio 1 | 30 | **cerrado**: 21 habilitadas, 6 con veredicto, 3 descartadas por licencia paga |
| B. Agencias científicas | 27 | **cerrado**: 23 integradas, 4 con veredicto |
| F. Cooperación y fundaciones | 29 | **cerrado**: 8 integradas, 21 con veredicto |
| A. Metabuscadores | 12 | **cerrado**: 4 integradas, 4 descartadas por licencia paga, 3 apagadas con medición. No queda nada por hacer |
| C. Fundaciones | 10 | **en curso** (Royal Society, Leverhulme, British Academy, Nuffield, Jacobs, WT Grant, Spencer, Lumina, Mastercard, Learning through Play) |
| G. Transferencia y retos | 19 | pendiente |
| D/E. Aceleradoras y crowdfunding | 31 | pendiente (expectativa baja: plataformas comerciales) |

### B. Cobertura de fechas — **prioridad declarada por el usuario**
Es el trabajo que se pidió antes de seguir sumando fuentes.

- Auditoría de 13 fuentes con más filas sin fecha → reparto: **5 clase A** (la fecha está y el parser no la tomaba), **6 clase C** (la fuente no publica cierre), 1 clase B.
- Arreglo de las 5 clase A: helper `extract_close_date_from_labels` + recuperación en tarjeta para `configurable_html`, `heading_list_html` y `generic_html`. Commit `bbe1de97`, desplegado.
- **Verificado en producción el 2026-11-19: el "+52" no existe, y el "+30" tampoco.** Medido sobre la base de `srv-ceitto`, corte 2026-11-18 (deploy del fix clase A), filas creadas por fuente con y sin `close_date`:

  | fuente | total | con fecha | pre-fix | pre con fecha | post-fix | post con fecha |
  | --- | --- | --- | --- | --- | --- | --- |
  | inct-brasil | 28 | 14 | 18 | 5 | 10 | **9** |
  | ncn-poland | 18 | 18 | 8 | 8 | 10 | 10 |
  | anii-uruguay | 15 | 0 | 15 | 0 | **0** | 0 |
  | simons-funding | 15 | 0 | 15 | 0 | **0** | 0 |
  | icetex-vigentes | 10 | 0 | 7 | 0 | 3 | **0** |

  - **`ncn-poland` no es ganancia**: ya estaba en 8/8 antes del fix. Se le atribuyó +9 sin serlo.
  - **La causa real: `connector_config.date_labels` está vacío en cuatro de las cinco.** Sólo `simons-funding` declara dos (`Deadline:`, `Closing:`). La recuperación por etiquetas del fix **no puede dispararse donde no hay etiquetas declaradas**. `anii` ve 134 items y `simons` 17 por corrida; ninguno produce una fecha.
  - **`inct-brasil` y `ncn-poland` no son `configurable_html`**: sus fechas salen de conectores propios. Funcionan con `date_labels` vacío, y por eso su mejora **no valida** el fix de etiquetas.
  - Ganancia atribuible al fix de etiquetas: **ninguna medida todavía**. `inct-brasil` mejoró (5/18 → 9/10) pero por su conector dedicado, no por `extract_close_date_from_labels`.
- **Segunda medición (2026-11-19): el `dom_hash` era una pista falsa.** Las cinco corrieron con éxito después del fix (`last_success_at` entre el 18-nov 19:33 y el 19-nov 01:26), todas con `consecutive_empty_runs=0`, `selector_failures=0` y `dom_hash` poblado (64 chars). Limpiar `dom_hash` no habría cambiado el resultado: nada saltea el parseo. **El `UPDATE` autorizado no se ejecutó porque la medición volvió falsa su premisa.**
- **`mit-solve` no está parkeada: está rota.** Es `source_type: api` y falla con `Multiple cookies exist with name=XSRF-TOKEN`, intercalando corridas `skipped`. Última corrida con datos: 18-nov 19:28 (3 encontrados, 2 creados). Sus 4 filas tienen las 4 la fecha.
- **Defecto de métrica**: las corridas `skipped` actualizan `last_success_at` (`mit-solve`, 18-nov 23:42). Una fuente que sólo saltea se reporta sana, y eso esconde el fallo.
- **Pendiente**: para cerrar la cobertura de fechas el trabajo es **declarar `date_labels` por fuente** donde la página publica cierre, no tocar `dom_hash`. Requiere verificar la página de cada una antes de escribir la config.
- **`job-60` no resuelve**: no es `source_runs.id` ni `tasks.id` (ambos UUID) y no existe tabla `jobs`. Es un identificador de un sistema externo al stack.
- **Pendiente**: auditar las ~17 fuentes restantes de la lista de "más filas sin fecha".

### B-bis. Deuda abierta de cobertura
- **`faperj-brasil`: precisión, no fechas.** 50 candidatos, de los cuales ~26 son enlaces de navegación ("veja a lista…", "confira a listagem…") que entran como convocatorias sin fecha. Los 24 editais reales tienen fecha, pero **todas vencidas**, así que la política los descarta correctamente.
- Intentos fallidos y por qué: quitar `main p`/`main li` no cambió nada (esos selectores matchean **0 nodos**); medido después, el ruido sale de `section.corpo-interna a[href*='Edital']` (149 nodos, 51 editais, 90 nav).
- **No hay arreglo por selector**: editais y ruido comparten estructura (`div.tamanho-fonte`, `p`, `span`); sólo los distingue el texto.
- Arreglo posible: filtro por texto en el conector configurable (`title_must_match`). Es código compartido por ~120 fuentes → tarea propia, no ajuste de config. Se hará cuando el patrón se repita en otra fuente.

### B-ter. Deuda de cobertura, tercera ronda (2026-11-18, verificada)
- **Fecha inventada en texto de tarjeta — latente, no activa.** `configurable_html` aplica `extract_close_date(text)` al texto completo de la tarjeta antes de probar las etiquetas declaradas. Una card de `fondo-emprender-sena` toma `2026-08-10` de la prosa *"terremoto del 10 de agosto de 2026"*.
  - **Impacto actual: cero.** Verificado en la base: no existe ninguna fila con esa fecha, porque es pasada y la política de vigencia la descarta antes de persistir.
  - **Cuándo corrompe**: si la prosa de una tarjeta contiene una fecha **futura** sin etiqueta, se guarda como cierre. Eso todavía no ocurrió.
  - **Arreglo**: exigir etiqueta en el camino de tarjeta (`extract_close_date(..., require_label=True)`) en vez de aceptar el fallback sin etiqueta. Código compartido por ~120 fuentes config → requiere el diferencial completo antes de desplegar.
- **ANII pierde una convocatoria abierta por título cosmético.** `anii_uruguay.NOISE_TITLES` incluye `"investigación"`, así que una de sus dos llamadas abiertas se descarta y el candidato que sobrevive queda titulado con la celda de fechas. Las fechas son correctas; el título no.

### C. Salud del pipeline
- Scheduler sano: `overrun=0` en 15 minutos de monitoreo, lag con picos de 86–94 s que se resuelven solos.
- Techo: 90 → 180 → 300 → 180 → **240 s**. La última subida se justificó con dos picos medidos y dos fuentes cortadas por presupuesto (Canadá, Eurimages).
- **Pendiente**: re-medir cuántas fuentes siguen con `TimeoutError: ejecución interrumpida` (eran 13 con techo de 180).
- Triaje de las fuentes sin filas: 83 ticks sanos (`dom_skip`), 10 sin correr (nuevas), 7 descartan por política, 3 bloqueos externos. **Cero bugs de parser.**

### C-bis. Corte por presupuesto: qué se pierde y qué no (2026-11-18, medido en código)

El techo se subió cuatro veces (90 → 180 → 300 → 180 → 240 s) sin tocar la causa. Una corrida cortada ni se pierde entera ni se guarda entera: hay **tres vectores distintos**, y sólo uno es silencioso.

- **Barrido por API: el `rollback` descarta lo ya escrito de esa fuente.** `budget_seconds = 2 * per_connector_timeout_seconds` (`sources.py:76`); al vencer, `worker_db.rollback()` (`sources.py:88`) revierte el trabajo flusheado de la fuente antes de `_fail_hung_source_runs` (`sources.py:33`). Es la única pérdida sin rastro: la corrida queda como fallo y no hay registro de lo que alcanzó a entrar.
  - **Arreglo**: commitear la fuente antes del `rollback`, o pasar el presupuesto vencido a la cola de pendientes en vez de descartarlo.
- **Cancelación en el worker: no hay flush.** `runner.py:1129-1142` marca `run.error_message` y re-lanza `CancelledError` sin flush; el cierre de sesión revierte. Sin handler de SIGTERM (`worker.py:127-129`) ni `stop_grace_period` en los compose, un reinicio de Docker da 10 s de gracia y después SIGKILL.
  - **Arreglo**: `stop_grace_period` + handler que cierre la fuente en curso. `mark_stale_runs_failed` (`recovery.py:20`) repara el estado de la corrida, no los datos.
- **Timeout de scrape: los datos entran, la contabilidad no.** `_handle_run_error` (`runner.py:967`) escribe `items_failed = 1` y **no** llama a `_finalize_run`, así que la corrida parece fallida aunque sus filas hayan commiteado en `main.py:284`. Queda habilitada la re-corrida sobre lo que ya entró.
  - **Arreglo**: finalizar la corrida con lo contado antes de marcar el error.

Lo que **sí** está resuelto: el excedente del cap de persistencia no se pierde, se encola en la cola durable (`run_source_inline` drena FIFO antes del fetch; T5 desplegado en prod, `0024`).

**Decisión (2026-11-18): arreglo de fronteras, no del núcleo.** `runner.py` nunca commitea, sólo hace `flush()`; los commits viven en `main.py:284` y `sources.py:101`. Eso acota el diferencial a tres puntos de frontera más el compose, **fuera** del bucle de persistencia, y es lo que lo hace viable en sesión propia en vez de riesgoso. Subir el techo otra vez no es la alternativa: reduce la frecuencia de los tres vectores y no corrige ninguno.

### D. Deuda técnica
- Tipado de 7 archivos (`common.py`, `ai.py`, `development_aid`, `cultured_api`, `probe.py`, `dashboard.py`, `opportunities.py`): todos verificados con pyright en **0 diagnósticos**.
- `_batch_enrich` acotado al presupuesto (`_batch_enrich_bounded`) con 3 tests.
- Tests de conteo de catálogo actualizados a 269.
- **Comando de tests correcto**: `cd apps/api && .venv-sys/bin/python -m pytest` (3.080 tests colectados). `pytest` a secas desde la raíz falla con `ModuleNotFoundError: No module named 'app'`, y `make test` sólo funciona con el stack levantado porque ejecuta dentro del contenedor.
- **Pendiente**: la cola de deuda de tipado sigue existiendo; se cierra de a un archivo cuando el checker la señala.

### E. Decisiones del usuario
| Decisión | Estado |
|---|---|
| Licencias pagas | **resuelto**: todo lo que exija licencia paga se descarta |
| Funding Radar | descartado por su vía paga |
| ICETEX SNIBCE | queda apagada |
| GrantBite / `curl_cffi` | no se instala |
| ADB | apagada |
| CA de mitmproxy | no se ejecuta (solo para sesiones autenticadas) |
| Estrategia del branch | **medida (2026-11-19), decisión abierta**: `prod-produccion` está **651 adelante y 3 atrás**. `origin/main` tocó 8 archivos (4 tests, 1 Dockerfile, 2 docs, 1 script), solapa en **uno solo** (`scripts/backfill_llm_extraction.py`) y **no aporta ninguna migración** ausente acá (26 acá vs 18 en main, superconjunto). El riesgo no es integrar `main`: es publicar los 651. |

## 3. Errores cometidos hoy (para no repetirlos)

1. **Tres diagnósticos equivocados** por concluir una causa antes de verificar el mecanismo: el batch "más rápido" (era 6x más lento), el enriquecimiento "se come el presupuesto" (esas fuentes no lo usaban), el "hueco del extractor" en findeter (la página devolvía dos contenidos distintos según la llamada).
2. **Dos veces declaré cerrado** un arreglo de tipado verificado con `ruff`/`mypy` en vez de con **pyright**, que era la herramienta que había reportado el problema.
3. **Tres veces medí el efecto de un cambio de `parse()` sin limpiar `dom_hash`**, así que la corrida se saltaba el parseo y medía el código viejo.
4. **Una edición mía apagó la fuente equivocada**: busqué "el siguiente `enabled: True`" en un archivo de 5000 líneas y cayó en otra entrada. Lo destapó revisar el diff de un worker, no un test.

**Reglas que salen de esos errores:**
- Medir primero, afirmar después. Nunca al revés.
- Verificar con la herramienta que reportó el problema.
- Para medir un cambio de `parse()`: `update sources set dom_hash = null` primero.
- Anclar ediciones en algo único de la entrada, y leer la entrada completa después de editar.

## 4. El plan, en orden

**Fase 1 — Cerrar cobertura (frente abierto).**
1. Verificar el +52 fechas en producción (`job-60`).
2. Si se confirma: auditar las ~17 fuentes restantes con más filas sin fecha, misma clasificación A/B/C, arreglar sólo las A.
3. Si no se confirma: revisar el arreglo antes de seguir (el problema está en el código, no en las fuentes).

**Fase 2 — Volver a integración, un grupo por vez.**
Orden por valor esperado: A (12) → C (10) → G (19) → D/E (31). Cada grupo: auditar → implementar → verificar en vivo → desplegar → cerrar.

**Fase 3 — Deuda y entrega.**
- Re-medir timeouts con techo de 240.
- Decidir la estrategia del branch.


## 4-bis. Verificación de los diagnósticos corregidos (2026-11-18, re-medidos)

Los cuatro diagnósticos que en su momento fueron equivocados se re-midieron con el método correcto. **Las cuatro correcciones se sostienen:**

| Corrección | Re-medición |
|---|---|
| El batch escapaba al presupuesto | `_batch_enrich_bounded` lo envuelve en `asyncio.wait_for`; verificado en el código |
| UNGM/TED/AfDB/CAF no usaban enriquecimiento de detalle | Los cuatro están **fuera** de `DETAIL_ENRICHMENT_PILOT_KEYS` |
| findeter no tenía hueco de extractor | Tres llamadas seguidas: **366.768 / 15.951 / 15.951 bytes** |
| faperj no tenía hueco de extractor | 50 candidatos, 25 con fecha, **0 futuras y 25 pasadas** → vigencia las filtra |

## 5. Regla de trabajo desde ahora

Un frente activo por vez. Cuando una tarea produce un hallazgo lateral (un bug de tipado, una fuente mal apagada), **se anota acá y no se ejecuta** hasta que el frente actual esté cerrado. La excepción es un bug que rompe producción, y se trata como incidente con su propio ciclo.
