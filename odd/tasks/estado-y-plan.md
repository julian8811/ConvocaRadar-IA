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
- **Pendiente**: verificar el +52 fechas en producción (`job-60`, con `dom_hash` limpio). Sin esa verificación, el arreglo es una promesa.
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

### D. Deuda técnica
- Tipado de 7 archivos (`common.py`, `ai.py`, `development_aid`, `cultured_api`, `probe.py`, `dashboard.py`, `opportunities.py`): todos verificados con pyright en **0 diagnósticos**.
- `_batch_enrich` acotado al presupuesto (`_batch_enrich_bounded`) con 3 tests.
- Tests de conteo de catálogo actualizados a 269.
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
| Estrategia del branch | **abierta**: `prod-produccion` está ~640 commits sobre `origin/main` |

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
