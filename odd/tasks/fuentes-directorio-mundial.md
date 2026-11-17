# Fuentes del directorio mundial — gap contra el catálogo e integración

Feature ODD. Origen: `directorio_mundial_plataformas_y_convocatorias.md` (139 líneas, 44 URLs únicas, fecha de recopilación 2026-11-16).
Estado del gap (verificado por host exacto contra `apps/api/app/db/seed.py`, 211 entradas): **13 ya cubiertas**, **5 en el mismo dominio con otro portal**, **25 dominios nuevos**.

## Specs

**S1 — Gap explícito.** Toda fuente que reporta el documento debe quedar clasificada contra el catálogo existente y la clasificación debe ser reproducible, no a ojo. Criterio: comparación por host exacto de `base_url`/`allowed_domains`; un subdominio distinto es fuente distinta. Enunciado del usuario: *"analiza si todas las fuentes que reporta el documento ya las tenemos?"*

**S2 — Integración con scraper dedicado.** Cada fuente faltante se integra con conector propio, siguiendo los patrones del repo: `@register("<key>")`, `allowed_domains` exactos, `fetch()`/`parse()`/`validate()` sobre `RawSourceResult`, `thin_fill_candidates`/`extract_close_date`, presupuesto de dominio y respeto de `robots.txt`/ToS, render opt-in (Playwright) solo cuando el HTML plano no alcanza, fixture HTML y test por conector, y cuarentena visible de lo descartado. Enunciado: *"se deben integrar con su scraper dedicado con conector bajo buenas practicas"*.

**S3 — Ingeniería inversa de plataformas.** Las plataformas cuyo listado no es HTML servido (SPA/JSON/anti-bot) se analizan con `https://github.com/morluto/rea` y `https://github.com/mitmproxy/mitmproxy`: captura HAR con mitmproxy, análisis del HAR y de la página con REA, y de ahí el contrato del endpoint. Enunciado: *"aplicarles ingeniería inversa para ver como funcionan con https://github.com/morluto/rea https://github.com/mitmproxy/mitmproxy"*.

**S4 — Instalación y guía de ejecución.** Las herramientas se instalan si faltan y se documenta cómo se ejecutan. Enunciado: *"si necesitas instalalos hazlo y me dices como se ejecutan luego"*.

**S5 — No automatizar lo que no se puede automatizar legalmente.** Fuentes con licencia institucional o login (`Pivot-RP https://clarivate.com/academia-government/scientific-and-academic-research/research-funding-analytics/pivot-rp-funding/`, `GrantForward https://www.grantforward.com/`, `Devex https://www.devex.com/`) no reciben scraper hasta que exista autorización de acceso; se registran como pendientes con el motivo. Base: la propia advertencia del documento y el criterio ya vigente en el repo.

## Specs de fuentes (URLs exactas del documento)

**Agregadores.** `funding-radar https://fundingradar.eu/` · `grantbite https://www.grantbite.com/en/coverage` · `proposia https://proposia.ai/open-calls` · `terra-viva-grants https://www.terravivagrants.org/` · `opportunity-desk https://opportunitydesk.org/` · `fundsforngos https://www.fundsforngos.org/` · `f6s-programs https://www.f6s.com/programs` · `vc4a-programs https://vc4a.com/programs/`

**Institucionales.** `grantconnect-au https://www.grants.gov.au/` · `canada-research-calendar https://www.canada.ca/en/research-coordinating-committee/program-calendar.html` · `caf-convocatorias https://www.caf.com/es/trabaja-con-nosotros/convocatorias/` · `ungm-notices https://www.ungm.org/public/Notice` · `adb-business-opportunities https://www.adb.org/business/project-procurement/business-opportunities` · `afdb-current-solicitations https://www.afdb.org/en/about-us/corporate-procurement/procurement-notices/current-solicitations` · `eit-opportunities https://www.eit.europa.eu/our-activities/opportunities` · `ted-search https://ted.europa.eu/` (API: `https://docs.ted.europa.eu/api/latest/search.html`) · `een-partnering https://een.ec.europa.eu/partnering-opportunities` · `icetex-snibce https://snibce.icetex.gov.co/` · `untourism-startups https://www.untourism.int/es/onu-turismo-competiciones-startup` · `eu-tourism-funding https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en`

**Transferencia e innovación abierta.** `inpart-campaigns https://www.inpart.io/network/campaigns` · `halo-science https://www.halo.science/` · `wazoku-innocentive https://www.wazoku.com/innocentive/` · `herox https://www.herox.com/` · `mit-solve https://solve.mit.edu/challenges` · `devpost https://devpost.com/` · `yet2 https://www.yet2.com/`

**Ya cubiertas (no se re-integran).** `ec.europa.eu` (horizon-europe-sedia), `grants.gov` (grants-gov-rss), `ukri.org` (ukri-opportunities), `twas.org` (twas-opportunities), `iadb.org` (idb-calls-proposals), `projects.worldbank.org` (world-bank-procurement), `cinea.ec.europa.eu` (eu-life-calls-cinea), `eurekanetwork.org` (eureka-network-biotech), `fontur.com.co` (fontur-programas), `procolombia.co` (procolombia-convocatorias), `minciencias.gov.co` (minciencias), `sena.edu.co` (sena-convocatorias, fondo-emprender-sena), `simpler.grants.gov` (simpler-grants).

## Tasks

Cada conector es una tarea: conector + fixture + test + entrada de seed, en una sola unidad de commit.

| ID | Spec | Fuente(s) | Ruta | Commit |
|---|---|---|---|---|
| T1 | S5 | Triaje legal: Pivot-RP, GrantForward y Devex **descartadas** por licencia paga (decisión del usuario, 2026-11-17) | inline | — |
| T2 | S2 | `caf-convocatorias` (incluye RE-SET turismo, cierre 2026-11-21) | worker | pendiente |
| T3 | S2 | `ungm-notices` | worker | pendiente |
| T4 | S2 | `adb-business-opportunities` | worker | pendiente |
| T5 | S2 | `afdb-current-solicitations` | worker | pendiente |
| T6 | S2 | `grantconnect-au` | worker | pendiente |
| T7 | S2 | `canada-research-calendar` | worker | pendiente |
| T8 | S2 | `eit-opportunities` | worker | pendiente |
| T9 | S2 | `ted-search` (preferir API documentada) | worker | pendiente |
| T10 | S2 | `een-partnering` | worker | pendiente |
| T11 | S2 | `icetex-snibce` | worker | pendiente |
| T12 | S2 | `untourism-startups` + `eu-tourism-funding` | worker | pendiente |
| T13 | S2 | `terraviva`, `opportunity-desk`, `fundsforngos`, `grantbite`, `funding-radar` | worker | pendiente |
| T14 | S3 | REA+mitmproxy sobre `f6s.com`, `vc4a.com`, `proposia.ai` | inline | — |
| T15 | S2 | Conectores de T14 según el contrato descubierto | worker | pendiente |
| T16 | S3 | REA+mitmproxy sobre `inpart.io`, `halo.science`, `wazoku.com` | inline | — |
| T17 | S2 | `herox`, `mit-solve`, `devpost`, `yet2` | worker | pendiente |
| T18 | S4 | Documentar ejecución de mitmproxy y REA en `docs/scraper.md` | inline | — |

## Log

**L1 (pedido del usuario, literal):** "/mnt/c/Users/ASUS/Downloads/directorio_mundial_plataformas_y_convocatorias.md analiza este documento de plataformas y fuentes de convocatorias, pero analiza si todas las fuentes que reporta el documento ya las tenemos? y si no las tenemos, se deben integrar con su scraper dedicado con conector bajo buenas practicas. Y las plataformas, sería bueno aplicarles ingeniería inversa para ver como funcionan con https://github.com/morluto/rea https://github.com/mitmproxy/mitmproxy, si necesitas instalalos hazlo y me dices como se ejecutan luego"

**L2 (evidencia, 2026-11-16):** gap calculado por host exacto sobre las 211 entradas de `seed.py` → 13 cubiertas, 5 mismo-dominio-otro-portal, 25 dominios nuevos. La primera pasada con match por sufijo de dominio dio 18 falsos "ya las tenemos" (colisión en `*.europa.eu`); queda descartada como criterio.

**L4 (evidencia, 2026-11-16 — CAF cerrado):** el fetch real devolvía 87.743 bytes (página real, no el shell) y aun así 0 candidatos: el detector de challenge marcaba por `_Incapsula_Resource`, que el WAF inyecta **también** en la página buena. Corregido a detección estructural (marcador **y** cero links de detalle). Tras el fix: **3,0s, 12 candidatos, 12 con `close_date`**, incluida RE-SET con cierre 2026-11-21 (coincide con el documento). Efecto colateral del fix: el fetch pasó de 45,6s a 3,0s porque ya no agota el presupuesto de 25s esperando un challenge que no existe. Fuente habilitada (`enabled: True`). Caveat: `www.caf.com` sirve `robots.txt` detrás del WAF (shell, no texto), así que la política no es verificable por máquina.

**L5 (hallazgo ajeno):** `admin.py:627,648` (`backfill_close_dates_ai_admin`, `backfill_funding_amounts_ai_admin`) eran `def` sincrónicos que llamaban sin `await` a `backfill_close_dates_ai` / `backfill_funding_amounts_ai` (`async def` en `services/analytics.py:154,206`). El endpoint devolvía una corrutina y el backfill nunca corría. **Resuelto** con `asyncio.run` (patrón de `execute_source_run_locally`) en el commit `17a65b7b`.

**L3 (entorno):** `node v22.19.0` no cumple el mínimo de REA (22.x ≥ 22.23.4 / 24.x ≥ 24.22.1), por eso REA se instala contra un Node aislado en `~/.local/rea-node` y **no** se toca el Node que corre el harness. `mitmproxy` se instala con `pipx` (aislado). `rea setup` **no** se ejecuta: reescribe la configuración MCP de los agentes y requiere aprobación explícita.

**L6 (evidencia, banca en producción):** UNGM y AfDB corren en el server y parsean bien (30 y 18 candidatos, `detail_enriched` 100%), pero persistían casi nada: UNGM 28 post-política → 2 creadas; AfDB 4 → 0. Ambas corridas en **85,1s / 85,0s**. Causa raíz medida en la config del server: `scraping_max_source_seconds=90` con `PERSIST_TIME_RESERVE_SECONDS=5.0` y `extraction_batch_enabled=False`, así que el enriquecimiento de detalle serial se comía el presupuesto antes de persistir. No era un defecto del conector.

**L7 (entregas — frontera de slices):** `prod-produccion` está **602 commits / ~9.6k líneas** por delante de `origin/main`, así que la estrategia de entrega (PR encadenado, squash, o rama nueva) es una decisión aparte del feature. Commits de este feature: `58180619` salud de fuentes (skipped + vencida); `17a65b7b` backfills de admin; pendientes: conectores CAF, conectores bancos, opt-out de reachability, tests de catálogo, y tooling/documentación del pack de ingeniería inversa.

**L8 (defecto de código encontrado, sin arreglar):** `_batch_enrich` se invoca en `run_source_inline` **fuera** del bloque `asyncio.wait_for` que aplica `scraping_max_source_seconds`. Con `EXTRACTION_BATCH_ENABLED=false` nunca se ejecuta y el techo se respeta; al prenderlo, el presupuesto por fuente deja de aplicarse. Medido en el server: UNGM pasó de 85,1s a **550,0s** con batch activo, y AfDB terminó en `PendingRollbackError`. Conclusión operativa: el batch **no** se enciende en producción hasta mover su llamada dentro del presupuesto (o darle uno propio). El flag quedó en `false` en `.env` del server.

**L9 (ADB, intento de desbloqueo fallido con causa aislada):** se agregó un knob de scroll a `render_page_html` (`scroll_steps`) y se probó en ADB: 99.628 bytes, 55,7s, **0 bloques**. Se descartó el route handler (sólo aborta image/media/font). La captura con navegador real detrás de mitmproxy dio el veredicto: **`adb.org` responde 403 de Cloudflare al navegador también** (21 entradas, 1×403 en el listado, 0 peticiones a SearchStax). O sea: el widget no monta porque no hay página, y la vía del endpoint de terceros no existe hasta que Cloudflare deje pasar. ADB queda `enabled: False`; reintentar sólo desde otra red o cuando cambie el bloqueo.

**L10 (política de licencias, decisión del usuario 2026-11-17):** *todo lo que exija licencia paga se descarta*. Aplicado a Pivot-RP (Clarivate), GrantForward y Devex: **ninguna tiene conector ni entrada de seed** (verificado: 0 ocurrencias). No se reintentan. `funding-radar` entra en la misma bolsa por evidencia: su página `/licence` (verificada 2026-11-17) ofrece CC BY-NC 4.0 para uso no comercial con atribución, pero dice literalmente "Commercial or systematic reuse — a paid …" y "And why not fully open: the paid …", es decir que la reutilización sistemática tiene **vía paga**. El conector, el fixture y los tests quedan en el repo como material deshabilitado; no se pide permiso ni se habilita.
