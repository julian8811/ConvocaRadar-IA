# Cobertura de fechas por configuración + mit-solve

Cerrar el frente de cobertura de fechas actuando sobre `date_labels` por fuente donde la
página publica cierre, y reparar el conector API de `mit-solve`.

## Specs

S1. El usuario ordenó primero `dom_hash` y luego `mit-solve`:
«primero dom_hash y luego mit-solve».
Estado: la mitad de `dom_hash` quedó **anulada por medición** — las cinco fuentes corrieron
post-fix, ninguna saltea el parseo, y `date_labels` vacío es la causa real. No se ejecutó
ninguna escritura sobre `dom_hash`.

S2. El usuario aceptó la recomendación completa:
«Realiza según tu recomendación».
La recomendación literal fue:
«1. **`date_labels` por fuente** — es el arreglo real de la cobertura de fechas. Toca config
del seed (cuatro entradas), requiere ver antes qué publica cada página, y es desplegable y
reversible. Es el trabajo que de verdad cierra el frente de cobertura.
2. **`mit-solve`** — bug de cookies XSRF en el fetcher de API. Código compartido, así que
necesita su diferencial.
3. **`last_success_at` de los `skipped`** — chico, y hace que el panel deje de mentir. Es el
de mejor relación costo/beneficio de los tres.»

S3. El ítem 3 de esa recomendación queda **descartado por medición**, no por criterio:
`runner.py:884-890` refresca `last_success_at` sólo cuando
`skipped_unchanged = scrape_stats["dom_unchanged_skipped"]`, con el comentario de diseño
«refresh last_success_at so steadily static sources don't drift stale» (`runner.py:847-849`).
Verificado en producción: los `skipped` de `mit-solve` llevan el log
«DOM unchanged since last scrape, parse skipped». Cambiarlo haría derivar a `stale` a toda
fuente estática: sería una regresión. No se implementa.

S4. La recomendación 1 estaba subdimensionada: no son «cuatro entradas». La clasificación
previa cuenta **45 fuentes en `sin_fecha`**. El trabajo real es un triaje por fuente, no una
tanda de ediciones, y cada una exige probar antes que la página publica el cierre.

## Tasks

| ID | Qué | Specs | Ruta | Commit |
|----|-----|-------|------|--------|
| T1 | Triaje: clasificar las fuentes con 0 fechas por tipo de conector y decidir cuáles son arreglables por `date_labels` | S2, S4 | inline | — |
| T2 | Verificar en la página de cada fuente candidata si publica cierre y con qué etiqueta | S2, S4 | inline | — |
| T3 | Escribir `date_labels` en el seed de las fuentes verificadas + tests | S2 | inline | — |
| T4 | `mit-solve`: el fix `45fd104e` ya está en repo y en el contenedor de prod; queda endurecer la selección de la cookie (orden del jar ≠ recencia) y verificar en vivo | S2 | worker | — |

## Entrega

- Slice de esta feature: `0afc8f73` (código + tests de mit-solve), `3c3dd059` (medición de premisas), `7a38e785` (`make test-local`).
- Estado de la rama al cerrar: `prod-produccion` acumula **654 commits / ~52.437 líneas autoradas** sobre `origin/main`, muy por encima del corte de ~400 líneas. **La estrategia de entrega está pendiente de decisión del usuario** y es condición previa al próximo commit de esta rama.
- Medición que informa esa decisión (2026-11-19): `origin/main` está **3 commits adelante**, toca **8 archivos**, solapa en **1** (`scripts/backfill_llm_extraction.py`) y **no aporta ninguna migración ausente** (26 acá vs 18 allá). Integrar `main` es barato; lo caro es publicar los 651.
- **Decisión del usuario (2026-11-19): integrar `origin/main` y después publicar.** Resultado: el merge ya existía (`3b394437`, padres `7a38e785` + `087cab4b`); tras `git fetch`, `origin/main` está **0 adelante / 655 detrás** de `prod-produccion` y `git diff prod-produccion...origin/main` sale **vacío**. No hubo conflicto que resolver. El estado ODD pendiente quedó en `54217722`.
- **Diferencial de la suite (obligatorio antes de publicar).** Suite completa: `66 failed, 3016 passed` (181 s). Para separar deuda previa de regresión del merge corrí el mismo subconjunto de 13 archivos en dos árboles: `7a38e785` (pre-merge) → **41 failed / 89 passed**; `54217722` (post-merge) → **40 failed / 90 passed**. El merge **no agregó ninguna falla**. `origin/main` ni siquiera contiene `test_prod_overlay_pr2.py` (13 de esas fallas son de tests exclusivos de esta rama). Causa dominante de la deuda: expectativas viejas frente a comportamientos revertidos a propósito en producción (gate de vigencia, `L11` de `scraper-mejoras-medicion.md`).
- **Bloqueo de publicación (RDD).** `assess` sobre el rango comprometido: 295 archivos, **52.603 líneas**, `nativeRisk: high` (`auth.py` en hot path, `scripts/classify_sources.py` con bit ejecutable, `scripts/rea-web.sh`), `reviewDue: true` por `high_risk`. El usuario ordenó intentar el review del rango completo igual: terminó en `lens_context_budget_exceeded` (**no se creó autoridad de review**: `mutation_outcome: not_started`, `mutation_performed: false`, `lineage_id: review-22c737ad98199ec5`, `replayability: not_replayable`). Nada quemado, nada que abandonar. El guard de pre-entrega sigue bloqueando el push; reintentarlo en las condiciones que pide (sin waits de background) devuelve el mismo bloqueo.
- **Respaldo aplicado (decisión del usuario: `git bundle`).** `backups/prod-produccion-20261119T100357Z.bundle`, 5.8 MB, `git bundle verify` → *the bundle records a complete history*, HEAD `54217722`, sha256 `88f90fd4745954e77b4fe42466256280441446804291e78cd443649e0a26ee93`. `backups/*.bundle` agregado a `.gitignore`. **El push queda pendiente**: sólo lo desbloquea trocear la rama en slices revisables bajo el presupuesto de contexto, o que el usuario apague RDD en este clon.
- **Decisión del usuario (2026-11-19): no publicar.** `prod-produccion` queda **local** y respaldada por el bundle; el remoto no se toca. No se ejecutó push, no se apagó RDD en el clon y no se troceó la rama. Condición para retomar la entrega: trocear en slices revisables bajo el presupuesto de contexto, o desplegar algo concreto que la exija. Queda asumido y explícito el límite del respaldo: el bundle vive en `<repo>/backups/`, o sea en el **mismo disco** que el repo; no protege contra pérdida del equipo. Respaldo real exige copiarlo a un destino externo.

## Log

L1: «primero dom_hash y luego mit-solve»

L2: «Realiza según tu recomendación»

L3: Evidencia (2026-11-19). `anii` 134 items / 0 fechas, `simons` 17 / 0, `icetex` 11 / 0,
todas con `last_success_at` posterior al 18-nov y `dom_hash` de 64 chars. `date_labels`
vacío en 4 de 5; `simons` declara 2 y aun así saca 0. `inct` y `ncn` usan conectores
propios, así que su mejora no valida el fix de etiquetas.

L4: Medición (2026-11-19) sobre `mit-solve`. El `CookieConflict` **no puede originarse en el
código actual**: `_csrf_token` (`mit_solve.py:305-321`) itera `cookies.jar` y nunca llama
`cookies.get`. Verificado dentro del contenedor de producción: el helper está presente
(línea 321) y la imagen se reconstruyó hace ~1 h. Las tres corridas `failed` (11-17 23:31,
11-18 08:01, 11-18 18:29) son **anteriores** a ese deploy, así que el error observado
corresponde a código viejo.

L5: Defecto real que queda: `matches[-1]` asume que el orden del jar es recencia, y
`http.cookiejar` no ordena así. Con dos `XSRF-TOKEN` (`.mit.edu` y `solve.mit.edu`) puede
devolver el equivocado, y Laravel responde `419 Page Expired` en silencio. Eso es lo que
T4 debe arreglar, con test que fije el orden adverso.

L6: Decisión (2026-11-19): «No publicar ahora: dejar rama local + bundle». El remoto queda
intacto; `prod-produccion` sigue local con el respaldo
`backups/prod-produccion-20261119T100357Z.bundle`. No se apaga RDD ni se trocea la rama.
Riesgo aceptado explícitamente: el bundle está en el mismo disco que el repo.
