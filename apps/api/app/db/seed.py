import os

from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import SessionLocal, create_all
from app.models import Organization, OrganizationProfile, Role, Source, User


def _seed_faculties_if_needed(db, organization=None) -> None:
    try:
        from app.db.seed_faculties import seed_faculties_sync

        org_id = organization.id if organization is not None else None
        seed_faculties_sync(db, organization_id=org_id)
    except Exception:
        pass


def _seed_admin_user(db, organization) -> None:
    """Create the admin user from env vars if it doesn't exist yet.

    Reads ``ADMIN_EMAIL`` (default: "admin@convocarad.ar") and ``ADMIN_PW``
    from the environment (or a ``.env`` file loaded by pydantic-settings).
    """
    admin_email = os.environ.get("ADMIN_EMAIL", "admin@convocarad.ar")
    admin_pw = os.environ.get("ADMIN_PW")
    if not admin_pw:
        return  # no password configured → skip

    existing = db.scalar(
        select(User)
        .where(User.email == admin_email, User.organization_id == organization.id)
        .limit(1),
    )
    if existing:
        return  # already seeded

    user = User(
        email=admin_email,
        name=f"Admin {admin_email.split('@')[0]}",
        password_hash=hash_password(admin_pw),
        role=Role.admin.value,
        organization_id=organization.id,
    )
    db.add(user)


#: Fuentes deshabilitadas por dictamen: no son convocatorias con plazo, están
#: rotas o duplican otra fuente. Este set es el contrato único que verifican los
#: tests del catálogo; agregar o reactivar una fuente se hace acá y en su
#: definición (`enabled`), y `test_disabled_source_keys_match_flags` vigila que
#: ambos lados no se separen.
DISABLED_SOURCE_KEYS: frozenset[str] = frozenset(
    {
        "adaptation-fund-apply",
        "adb-business-opportunities",
        "anp-brasil",
        "ascun-convocatorias",
        "biodiversa-calls",
        "bogota-cultura-recreacion",
        "bogota-desarrollo-economico",
        "camara-bucaramanga-programas",
        "camara-comercio-bogota",
        "climateworks-programs",
        "cnpq-brasil",
        "dane-convocatorias",
        "dfg-grants",
        "educationusa-scholarships",
        "erc-grants",
        "eu-life-calls-cinea",
        "eureka-network-biotech",
        "eurimages-council-europe",
        "f6s-programs",
        "fondo-accion-convocatorias",
        "fontagro-convocatorias",
        "fontur-programas",
        "fundacion-biodiversidad-convocatorias",
        "funding-radar",
        "grantbite",
        "grants-gov-rss",
        "hhmi-programs",
        "icetex-snibce",
        "idb-calls-proposals",
        "idrd-convocatorias",
        "idt-noticias",
        "innpulsa-colombia-startup",
        "knight-hennessy-scholars",
        "macarthur-programs",
        "medellin-desarrollo-economico",
        "proinnovate-calendario",
        "proposia",
        "rhodes-scholarship",
        "royal-society",
        "segib-noticias",
        "sicon-bogota-estimulos",
        "universidad-nacional-colombia",
        "unwomen-innovate",
        "usa-gov-challenges",
        "who-tdr-grants",
        "yet2",
    }
)


def seed_default_sources(
    db, organization: Organization, *, force: bool = False, bootstrap_mode: bool = False
) -> dict[str, int]:
    """Insert or refresh the default source catalog for an organization.

    Safety rules (PR4-1):
    - If a source with the same key does not exist, INSERT it under the calling org
      (or as unowned when ``bootstrap_mode=True``).
    - If a source exists and is unowned (organization_id IS NULL), claim it
      under the calling org AND update its metadata.
    - If a source exists and is owned by another org, SKIP it — do not steal.
      ``force=True`` refreshes sources owned by the calling organization or
      still unowned; it never reassigns another organization's sources.

    When ``bootstrap_mode=True`` all sources are created WITHOUT an organization_id
    (``NULL``). This is used during the initial startup seed so that ANY org
    can later claim the sources when they register, instead of locking them
    to the bootstrap organization.

    Returns a stats dict with ``inserted``, ``updated``, ``skipped``, and
    ``total`` keys.
    """
    source_definitions = [
        {
            "key": "simpler-grants",
            "name": "Simpler Grants Search",
            "base_url": "https://simpler.grants.gov/search",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "federal funding"],
            "allowed_domains": ["simpler.grants.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "grants-gov-forecast",
            "name": "Grants.gov Forecast Search API",
            "base_url": "https://api.grants.gov/v1/api/search2",
            "country": "United States",
            "region": "North America",
            "source_type": "api",
            "category": ["grants", "federal funding"],
            "allowed_domains": ["api.grants.gov"],
            "scraping_frequency": "daily",
            "connector_config": {
                "oppStatuses": "forecasted",
                "note": "Via A: keyless search2 with oppStatuses=forecasted; "
                "replaces the RSS forecast feed (session-gated).",
            },
        },
        {
            "key": "grants-gov",
            "name": "Grants.gov Search API",
            "base_url": "https://api.grants.gov/v1/api/search2",
            "country": "United States",
            "region": "North America",
            "source_type": "api",
            "category": ["grants", "federal funding"],
            "allowed_domains": ["api.grants.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "grants-gov-rss",
            "name": "Grants.gov RSS Opportunities",
            # Deshabilitada 2026-10-15: ingesta 100% duplicada (449/0 en 30d,
            # 24/24 filas ya en grants-gov/simpler). grants-gov + simpler quedan.
            "enabled": False,
            "base_url": "https://www.grants.gov/rss/GG_OppModByCategory.xml",
            "country": "United States",
            "region": "North America",
            "source_type": "rss",
            "category": ["grants", "federal funding", "rss"],
            "allowed_domains": ["www.grants.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "nsf-funding-rss",
            "name": "NSF Funding Opportunities RSS",
            "base_url": "https://www.nsf.gov/rss/rss_www_funding_pgm_annc_inf.xml",
            "country": "United States",
            "region": "North America",
            "source_type": "rss",
            "category": ["grants", "research", "innovation"],
            "allowed_domains": ["nsf.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "nsf-funding",
            "name": "NSF Funding Search",
            "base_url": "https://www.nsf.gov/funding",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "innovation"],
            "allowed_domains": ["nsf.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "minciencias",
            "name": "Minciencias Convocatorias",
            "base_url": "https://minciencias.gov.co/convocatorias/todas",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "innovacion"],
            "allowed_domains": ["minciencias.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "icetex-vigentes",
            "name": "ICETEX Becas Vigentes",
            "base_url": "https://web.icetex.gov.co/becas/becas-para-estudios-en-el-exterior/becas-vigentes",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "cooperacion", "educacion"],
            "allowed_domains": ["web.icetex.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "icetex-otras-becas",
            "name": "ICETEX Otras Becas",
            "base_url": "https://web.icetex.gov.co/becas/becas-para-estudios-en-el-exterior",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "cooperacion", "educacion"],
            "allowed_domains": ["web.icetex.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "mineducacion-becas",
            "name": "MEN Becas y Convocatorias",
            "base_url": "https://www.mineducacion.gov.co/portal/micrositios-institucionales/Cooperacion-Internacional/Becas-convocatorias-y-premios-de-cooperacion-internacional/420940:Becas-y-convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "cooperacion", "educacion"],
            "allowed_domains": ["mineducacion.gov.co", "www.mineducacion.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "innpulsa",
            "name": "iNNpulsa Convocatorias",
            "base_url": "https://convocatorias.innpulsacolombia.com/api/convocatorias?active_only=true&include_private=false&include_archive=false",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "emprendimiento", "innovacion"],
            "allowed_domains": ["innpulsacolombia.com", "convocatorias.innpulsacolombia.com"],
            "scraping_frequency": "daily",
            # Apagada por medición (2026-11-18): TLS del sitio: el handshake
            # fallaba incluso con HTTP plano (ERR_SSL_VERSION_OR_CIPHER_MISMATCH).
            # Reactivada 2026-11-22: medido desde producción, el API responde
            # 200 JSON (88.582 B) y la pipeline real devuelve 78 candidatos con
            # cierre y URL, de los cuales 5 tienen cierre futuro. El fallo de TLS
            # era del sitio y ya no ocurre; el conector ya usa el API como
            # primera vía.
            "enabled": True,
        },
        {
            "key": "apc-colombia",
            "name": "APC Colombia Convocatorias",
            "base_url": "https://www.apccolombia.gov.co/seccion/modalidades-de-cooperacion",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "internacional"],
            "allowed_domains": ["apccolombia.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "ukri-opportunities",
            "name": "UKRI Funding Finder",
            "base_url": "https://www.ukri.org/opportunity/",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "innovation"],
            "allowed_domains": ["ukri.org", "www.ukri.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "unesco-call-for-proposals",
            "name": "UNESCO Call for Proposals",
            "base_url": "https://www.unesco.org/en/articles/call-proposals",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["cooperation", "research", "innovation"],
            "allowed_domains": ["unesco.org", "www.unesco.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='call']",
                    "main a[href*='proposal']",
                    "main a[href*='grant']",
                    ".list-view--item",
                    "main li a",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": [
                    "a[href*='call']",
                    "a[href*='proposal']",
                    "a[href*='grant']",
                    "a",
                ],
                "content_selectors": ["article", "main", ".list-view--item"],
                "date_labels": ["Deadline:", "Closing:", "Due:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "undef",
            "name": "UN Democracy Fund",
            "base_url": "https://www.un.org/democracyfund/en/apply-for-funding",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["cooperation", "governance", "funding"],
            "allowed_domains": ["un.org", "www.un.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "unwomen-innovate",
            "name": "UN Women Innovation Calls",
            "enabled": False,
            "base_url": "https://www.unwomen.org/en/how-we-work/innovation-and-technology",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["innovation", "cooperation", "global"],
            "allowed_domains": ["unwomen.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "novo-nordisk-grants",
            "name": "Novo Nordisk Foundation Grants",
            "base_url": "https://novonordiskfonden.dk/wp-json/wp/v2/grant?per_page=100&status=publish",
            "country": "Denmark",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "health", "biotech", "research"],
            "allowed_domains": ["novonordiskfonden.dk"],
            "scraping_frequency": "daily",
        },
        {
            "key": "wellcome-grants",
            "name": "Wellcome Trust Funding",
            "base_url": "https://wellcome.org/research-funding/schemes",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "health", "research"],
            "allowed_domains": ["wellcome.org", "www.wellcome.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "horizon-europe-sedia",
            "name": "Horizon Europe SEDIA API",
            "base_url": "https://api.tech.ec.europa.eu/search-api/prod/rest/search",
            "country": "European Union",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "research", "innovation", "horizon europe"],
            "allowed_domains": ["api.tech.ec.europa.eu", "ec.europa.eu"],
            "scraping_frequency": "daily",
        },
        {
            "key": "gates-foundation-grants",
            "name": "Gates Foundation Grant Opportunities",
            "base_url": "https://www.gatesfoundation.org/about/how-we-work/grant-opportunities",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "health", "development"],
            "allowed_domains": ["gatesfoundation.org", "www.gatesfoundation.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "dfg-grants",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "name": "DFG Funding Opportunities",
            "base_url": "https://www.dfg.de/en/research_funding/",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "funding"],
            "allowed_domains": ["dfg.de", "www.dfg.de"],
            "scraping_frequency": "daily",
        },
        {
            "key": "colfuturo-convocatorias",
            "name": "Colfuturo Crédito Beca",
            "base_url": "https://www.colfuturo.org/programas/credito-beca",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "cooperacion", "educacion"],
            "allowed_domains": ["colfuturo.org", "www.colfuturo.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "mincit-innovacion",
            "name": "MinCIT Convocatorias",
            "base_url": "https://convocatoriasturismo.mincit.gov.co/listado-convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "emprendimiento"],
            "allowed_domains": [
                "mincit.gov.co",
                "www.mincit.gov.co",
                "convocatoriasturismo.mincit.gov.co",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "lundbeck-foundation",
            "name": "Lundbeck Foundation Grants",
            "base_url": "https://lundbeckfonden.com/en/grants-prizes/apply-grants",
            "country": "Denmark",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "health", "neuroscience", "research"],
            "allowed_domains": ["lundbeckfonden.com"],
            "scraping_frequency": "daily",
        },
        {
            "key": "velux-foundation",
            "name": "Velux Fonden Current Calls",
            "base_url": "https://veluxfonden.dk/en/basic-page/current-calls",
            "country": "Denmark",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "sustainability"],
            "allowed_domains": ["veluxfonden.dk"],
            "scraping_frequency": "daily",
        },
        {
            "key": "isciii-convocatorias",
            "name": "ISCIII Convocatorias (BDN)",
            "base_url": "https://www.infosubvenciones.es/bdnstrans/api/convocatorias/busqueda?descripcion=Instituto+de+Salud+Carlos+III",
            "country": "Spain",
            "region": "Europe",
            "source_type": "api",
            "category": ["convocatorias", "health", "research"],
            "allowed_domains": [
                "infosubvenciones.es",
                "www.infosubvenciones.es",
                "isciii.es",
                "www.isciii.es",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "cdti-convocatorias",
            "name": "CDTI Convocatorias (BDN)",
            "base_url": "https://www.infosubvenciones.es/bdnstrans/api/convocatorias/busqueda?descripcion=CDTI",
            "country": "Spain",
            "region": "Europe",
            "source_type": "api",
            "category": ["convocatorias", "innovacion", "research"],
            "allowed_domains": [
                "infosubvenciones.es",
                "www.infosubvenciones.es",
                "cdti.es",
                "www.cdti.es",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "idrc-funding",
            "name": "IDRC Funding Opportunities",
            "base_url": "https://idrc-crdi.ca/en/funding",
            "country": "Canada",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "development"],
            "allowed_domains": ["idrc-crdi.ca", "www.idrc-crdi.ca"],
            "scraping_frequency": "daily",
        },
        {
            "key": "usaid-grants",
            "name": "USAID Grants (Grants.gov)",
            "base_url": "https://api.grants.gov/v1/api/search2",
            "country": "United States",
            "region": "Global",
            "source_type": "api",
            "category": ["grants", "cooperation", "international development"],
            "allowed_domains": ["api.grants.gov", "www.grants.gov", "grants.gov"],
            "scraping_frequency": "daily",
        },
        {
            "key": "giz-funding",
            "name": "GIZ Partner Funding",
            "base_url": "https://www.giz.de/en/partner/funding",
            "country": "Germany",
            "region": "Global",
            "source_type": "html",
            "category": ["cooperation", "development", "funding"],
            "allowed_domains": ["giz.de", "www.giz.de", "ausschreibungen.giz.de"],
            "scraping_frequency": "daily",
        },
        {
            "key": "eic-accelerator",
            "name": "EIC Accelerator (EU Funding)",
            "base_url": "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/calls-for-proposals",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "innovation", "startup", "eic accelerator"],
            "allowed_domains": ["ec.europa.eu"],
            "scraping_frequency": "daily",
        },
        {
            "key": "global-innovation-fund",
            "name": "Global Innovation Fund",
            "base_url": "https://www.globalinnovation.fund/apply-for-funding/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "innovation", "development", "social impact"],
            "allowed_domains": ["globalinnovation.fund", "www.globalinnovation.fund"],
            "scraping_frequency": "daily",
        },
        {
            "key": "procolombia-convocatorias",
            "name": "ProColombia Convocatorias",
            "base_url": "https://www.procolombia.co/convocatorias-exportaciones",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "exportacion", "turismo", "internacionalizacion"],
            "allowed_domains": [
                "procolombia.co",
                "www.procolombia.co",
                "groovy-hickory-42b.notion.site",
                "drive.google.com",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "anii-uruguay",
            "name": "ANII Uruguay Convocatorias",
            "base_url": "https://anii.org.uy/apoyos/investigacion/",
            "country": "Uruguay",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "innovacion", "emprendimiento"],
            "allowed_domains": ["anii.org.uy", "www.anii.org.uy"],
            "scraping_frequency": "daily",
        },
        # ================================================================
        # COLOMBIA — 30 new sources
        # ================================================================
        {
            "key": "sena-convocatorias",
            "name": "SENA Oferta Educativa",
            "base_url": "https://oferta.senasofiaplus.edu.co/sofia-oferta/buscar-oferta-educativa.html",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "formacion", "emprendimiento"],
            "allowed_domains": [
                "sena.edu.co",
                "www.sena.edu.co",
                "senasofiaplus.edu.co",
                "oferta.senasofiaplus.edu.co",
                "www.senasofiaplus.edu.co",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "rutann-convocatorias",
            "name": "Ruta N Medellín",
            "base_url": "https://www.rutanmedellin.org/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "emprendimiento"],
            "allowed_domains": ["rutanmedellin.org", "www.rutanmedellin.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "camara-comercio-bogota",
            "name": "Cámara de Comercio de Bogotá — Convocatorias",
            "base_url": "https://www.ccb.org.co/camara-comercio-bogota/nosotros/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "innovacion"],
            "allowed_domains": ["ccb.org.co", "www.ccb.org.co"],
            # Apagada por medición (2026-11-18): responde "Access Denied" de
            # Akamai (337 bytes, errors.edgesuite.net), así que el parser extrae
            # cero de una página de bloqueo. Misma clase que ADB y F6S.
            "enabled": False,
            "scraping_frequency": "daily",
        },
        {
            "key": "connect-bogota",
            "name": "Connect Bogotá Región",
            "base_url": "https://connectbogota.org/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "emprendimiento"],
            "allowed_domains": ["connectbogota.org", "www.connectbogota.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "bancoldex-convocatorias",
            "name": "Bancóldex Convocatorias",
            "base_url": "https://www.bancoldex.com/sobre-bancoldex/contrataciones/invitaciones-contratar",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "financiamiento", "emprendimiento"],
            "allowed_domains": ["bancoldex.com", "www.bancoldex.com"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["tbody tr", "table.views-table tbody tr"],
                "title_selectors": ["td:nth-child(2)", "td:nth-child(2) a"],
                "link_selectors": ["td:nth-child(1) a", "td:nth-child(7) a"],
                "content_selectors": ["article.node--type-contrato", ".node__content"],
                "date_labels": ["Fecha de cierre:", "Fecha de apertura:"],
                "detail_enrichment": True,
            },
        },
        {
            "key": "universidad-nacional-colombia",
            "name": "Universidad Nacional de Colombia — Investigación",
            "base_url": "https://investigacion.unal.edu.co/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "academia"],
            "allowed_domains": ["unal.edu.co", "investigacion.unal.edu.co"],
            "scraping_frequency": "daily",
            # Apagada por medición (2026-11-18): El render de Playwright falla (ERR_CONNECTION_REFUSED) y el conector cae a esa via; el sitio responde por HTTP plano. Requiere usar el camino httpx.
            "enabled": False,
        },
        {
            "key": "universidad-antioquia",
            "name": "Universidad de Antioquia — Investigación",
            "base_url": "https://www.udea.edu.co/investigacion/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "academia"],
            "allowed_domains": ["udea.edu.co", "www.udea.edu.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "artesanias-colombia",
            "name": "Artesanías de Colombia — Convocatorias",
            "base_url": "https://artesaniasdecolombia.com.co/PortalAC/C_convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cultura", "emprendimiento"],
            "allowed_domains": ["artesaniasdecolombia.com.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "innpulsa-colombia-startup",
            "name": "iNNpulsa Colombia — Startup y Emprendimiento",
            "base_url": "https://convocatorias.innpulsacolombia.com/api/convocatorias?active_only=true&include_private=false&include_archive=false",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "startup", "emprendimiento"],
            "allowed_domains": [
                "innpulsacolombia.com",
                "www.innpulsacolombia.com",
                "convocatorias.innpulsacolombia.com",
            ],
            "scraping_frequency": "daily",
            # Apagada por medición (2026-11-18): idem innpulsa: TLS del sitio inaccesible, no es problema del cliente.
            "enabled": False,
        },
        {
            "key": "colombia-productiva",
            "name": "Colombia Productiva — Convocatorias",
            "base_url": "https://www.colombiaproductiva.com/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "productividad", "industria"],
            "allowed_domains": ["colombiaproductiva.com", "www.colombiaproductiva.com"],
            "scraping_frequency": "daily",
        },
        {
            "key": "supersolidaria-convocatorias",
            "name": "SuperSolidaria — Convocatorias",
            "base_url": "https://www.supersolidaria.gov.co/es/content/convocatorias-superintendencias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "solidaria", "social"],
            "allowed_domains": ["supersolidaria.gov.co", "www.supersolidaria.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "fondo-emprender-sena",
            "name": "Fondo Emprender — SENA",
            "base_url": "https://www.fondoemprender.com/SitePages/FondoEmprenderConvocatoriasVigentes.aspx",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "capital-semilla"],
            "allowed_domains": ["fondoemprender.com", "www.fondoemprender.com"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["div.row"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='Conv']"],
                "content_selectors": ["article", ".page-content", "main"],
                # E19: the ficha opens with "Apertura: <date>" and closes
                # with "Cierre: <date>" inside the h2 Fechas block.
                "date_labels": ["Fecha de cierre:", "Cierre:", "Apertura:", "Deadline:"],
                "detail_enrichment": True,
            },
        },
        {
            "key": "camara-comercio-medellin",
            "name": "Cámara de Comercio de Medellín — Convocatorias",
            "base_url": "https://www.camaramedellin.com.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "innovacion"],
            "allowed_domains": ["camaramedellin.com.co", "www.camaramedellin.com.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "camara-comercio-cali",
            "name": "Cámara de Comercio de Cali — Convocatorias",
            "base_url": "https://www.ccc.org.co/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "innovacion"],
            "allowed_domains": ["ccc.org.co", "www.ccc.org.co"],
            "scraping_frequency": "daily",
        },
        # ================================================================
        # LATINOAMÉRICA — 20 new sources
        # ================================================================
        {
            "key": "conacyt-mexico",
            "name": "SECIHTI México (ex CONAHCYT) — Convocatorias",
            # CONAHCYT pasó a SECIHTI. conahcyt.mx responde un challenge de
            # Incapsula (212 B con httpx) y redirige; secihti.mx sirve el
            # listado con HTTP plano (180.959 B, 200). El listado mezcla un
            # JSON-LD de breadcrumb/website cuyos name+url no son convocatorias:
            # `embedded_json: false` lo apaga. Medido 2026-11-22: 10
            # convocatorias reales, 10 con URL y 10 con fecha de cierre.
            "enabled": True,
            "base_url": "https://secihti.mx/convocatorias/",
            "country": "Mexico",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["secihti.mx", "www.secihti.mx", "conahcyt.mx"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["article.type-convocatoria"],
                "title_selectors": ["a"],
                "link_selectors": ["a[href*='/convocatoria/']"],
                "content_selectors": ["article.type-convocatoria", "main"],
                "date_labels": ["Cierre:"],
                "detail_enrichment": False,
                "embedded_json": False,
            },
        },
        {
            "key": "fondecyt-chile",
            "name": "FONDECYT Chile",
            "base_url": "https://www.anid.cl/concursos/",
            "country": "Chile",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["anid.cl", "www.anid.cl"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".jet-listing-grid__item"],
                "title_selectors": ["h3"],
                "link_selectors": ["a[href*='concursos/']"],
                "content_selectors": [".jet-listing-grid__item"],
                "date_labels": ["Inicio:", "Cierre:", "Fecha estimada de fallo:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "anid-concursos",
            "name": "ANID Concursos",
            "enabled": True,
            "base_url": "https://anid.cl/concursos/",
            "country": "Chile",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["anid.cl", "www.anid.cl"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".jet-listing-grid__item"],
                "title_selectors": ["h3", "h2", "a"],
                "link_selectors": [
                    "a[href*='concursos/']",
                    "a.jet-engine-listing-overlay-link",
                    "a",
                ],
                "content_selectors": [".jet-listing-grid__item", "article", "main"],
                "date_labels": ["Inicio:", "Cierre:", "Fecha estimada de fallo:"],
                "detail_enrichment": False,
            },
        },
        # F3 (fuentes-cirugia-mayor): split aprobado por el usuario. La URL
        # agregada /postula/ no trae links de convocatorias en SSR (programas
        # solo en nav + secciones Vue); cada programa tiene pagina propia con
        # SSR extraible (descripcion + monto + bases PDF + link apply).
        {
            "key": "startup-chile-build",
            "name": "Start-Up Chile — Build",
            "enabled": True,
            "base_url": "https://startupchile.org/postula/build/",
            "country": "Chile",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "aceleradora"],
            "allowed_domains": ["startupchile.org", "www.startupchile.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["section", "article", "main"],
                "title_selectors": ["h1", "h2", "h3", "a"],
                "link_selectors": [
                    "a[href$='.pdf']",
                    "a[href*='apply']",
                    "a[href*='postula']",
                    "a",
                ],
                "content_selectors": ["main", "article", ".entry-content"],
                "date_labels": ["convocatoria", "hasta el", "Deadline:", "Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "startup-chile-growth",
            "name": "Start-Up Chile — Growth",
            "enabled": True,
            "base_url": "https://startupchile.org/postula/growth/",
            "country": "Chile",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "aceleradora"],
            "allowed_domains": ["startupchile.org", "www.startupchile.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["section", "article", "main"],
                "title_selectors": ["h1", "h2", "h3", "a"],
                "link_selectors": [
                    "a[href$='.pdf']",
                    "a[href*='apply']",
                    "a[href*='postula']",
                    "a",
                ],
                "content_selectors": ["main", "article", ".entry-content"],
                "date_labels": ["convocatoria", "hasta el", "Deadline:", "Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "startup-chile-ignite",
            "name": "Start-Up Chile — Ignite",
            "enabled": True,
            "base_url": "https://startupchile.org/postula/ignite/",
            "country": "Chile",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "aceleradora"],
            "allowed_domains": ["startupchile.org", "www.startupchile.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["section", "article", "main"],
                "title_selectors": ["h1", "h2", "h3", "a"],
                "link_selectors": [
                    "a[href$='.pdf']",
                    "a[href*='apply']",
                    "a[href*='postula']",
                    "a",
                ],
                "content_selectors": ["main", "article", ".entry-content"],
                "date_labels": ["convocatoria", "hasta el", "Deadline:", "Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "proinnovate-calendario",
            "name": "ProInnóvate Calendario",
            # Apagada por medición (2026-11-18): Su URL entrega 457 bytes en lugar del PDF; no hay documento que descargar.
            "enabled": False,
            "base_url": "https://calendario.proinnovate.gob.pe/",
            "country": "Peru",
            "region": "LatAm",
            "source_type": "pdf",
            "category": ["convocatorias", "innovacion", "emprendimiento"],
            "allowed_domains": [
                "proinnovate.gob.pe",
                "calendario.proinnovate.gob.pe",
                "www.proinnovate.gob.pe",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "conicet-argentina",
            "name": "CONICET Argentina — Becas y Convocatorias",
            "base_url": "https://convocatorias.conicet.gov.ar/",
            "country": "Argentina",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "becas"],
            "allowed_domains": ["conicet.gov.ar", "convocatorias.conicet.gov.ar"],
            "scraping_frequency": "daily",
        },
        {
            "key": "fapesp-brasil",
            "name": "FAPESP Brasil — Oportunidades",
            "base_url": "https://fapesp.br/oportunidades/",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["fapesp.br", "www.fapesp.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "cnpq-brasil",
            "name": "CNPq Brasil — Chamadas",
            # Deshabilitada 2026-10-15: la base apunta a un noticiero y solo
            # capturó basura de navegación; acuerdo sólo-convocatorias.
            "enabled": False,
            "base_url": "https://www.gov.br/cnpq/pt-br/assuntos/noticias/cnpq-em-acao",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "becas"],
            "allowed_domains": ["gov.br", "www.gov.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "concytec-peru",
            "name": "CONCYTEC Perú — Concursos",
            "base_url": "https://www.gob.pe/concytec",
            "country": "Peru",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["gob.pe", "www.gob.pe"],
            "scraping_frequency": "daily",
        },
        {
            "key": "conacyt-paraguay",
            "name": "CONACYT Paraguay — Convocatorias",
            "base_url": "https://www.conacyt.gov.py/convocatorias",
            "country": "Paraguay",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["conacyt.gov.py", "www.conacyt.gov.py"],
            "scraping_frequency": "daily",
        },
        {
            "key": "idb-calls-proposals",
            "name": "IDB Calls for Proposals",
            "enabled": False,
            "base_url": "https://www.iadb.org/en/how-we-can-work-together/calls-proposals",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "desarrollo"],
            "allowed_domains": ["iadb.org", "www.iadb.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                # Temporada de calls: la pausa por vacíos es esperada (medido
                # 2026-11-22: "no open calls"). El auditor la marca estacional.
                "seasonal": True,
                "list_selectors": [
                    "article",
                    ".card",
                    ".views-row",
                    "li.views-row",
                    "main a[href*='convocatoria']",
                    "main a[href*='call']",
                    "main a[href*='grant']",
                ],
                "title_selectors": ["h2", "h3", "h2 a", "h3 a", "a"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='call']",
                    "a[href*='grant']",
                    "a[href*='funding']",
                    "a[href*='challenge']",
                    "a[href*='prize']",
                    "a",
                ],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing:", "Cierre:", "Due:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fulbright-colombia",
            "name": "Fulbright Colombia",
            "enabled": True,
            "base_url": "https://fulbright.edu.co/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "convocatorias", "educacion", "movilidad"],
            "allowed_domains": ["fulbright.edu.co", "www.fulbright.edu.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".card",
                    "article",
                    ".elementor-post",
                    "div[class*='program']",
                ],
                "title_selectors": ["h2", "h3", "h4", "a"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='program']",
                    "a",
                ],
                "content_selectors": [
                    "article",
                    "main",
                    ".elementor-widget-container",
                ],
                "date_labels": [
                    "Cierre:",
                    "Deadline:",
                    "Convocatoria Abierta",
                    "Abierta",
                ],
                "detail_enrichment": True,
            },
        },
        {
            "key": "bid-convocatorias",
            "name": "BID — Adquisiciones y Licitaciones",
            "base_url": "https://www.iadb.org/en/how-we-can-work-together/procurement/procurement-projects",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "financiamiento", "desarrollo"],
            "allowed_domains": ["iadb.org", "www.iadb.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "oei-convocatorias",
            "name": "OEI — Convocatorias Iberoamericanas",
            "base_url": "https://oei.int/licitaciones-y-convocatorias/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "educacion", "cultura"],
            "allowed_domains": ["oei.int", "www.oei.int"],
            "scraping_frequency": "daily",
        },
        {
            "key": "cepal-convocatorias",
            "name": "CEPAL — Convocatorias",
            "base_url": "https://www.cepal.org/es",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo", "investigacion"],
            "allowed_domains": ["cepal.org", "www.cepal.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "flacso-convocatorias",
            "name": "FLACSO — Convocatorias Académicas",
            "base_url": "https://www.flacso.org/convocatorias",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "academia", "investigacion"],
            "allowed_domains": ["flacso.org", "www.flacso.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "aladi-convocatorias",
            "name": "ALADI — Oportunidades Comerciales",
            "base_url": "https://www.aladi.org/sitioaladi/convocatorias/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "comercio", "cooperacion"],
            "allowed_domains": ["aladi.org", "www.aladi.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "sgc-convocatorias",
            "name": "SGC — Convocatorias Geotérmicas LatAm",
            "base_url": "https://www.segib.org/convocatorias/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "desarrollo"],
            "allowed_domains": ["segib.org", "www.segib.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "parlatino-convocatorias",
            "name": "Parlatino — Convocatorias",
            "enabled": True,
            "base_url": "https://parlatino.org/?s=convocatoria",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "politica", "cooperacion"],
            "allowed_domains": ["parlatino.org", "www.parlatino.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["article", ".post", "h2"],
                "title_selectors": ["h2 a", "h3 a", "a", "h2"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='beca']",
                    "h2 a",
                    "a",
                ],
                "content_selectors": ["article", ".post", "main"],
                "date_labels": ["Deadline:", "Cierre:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        # ================================================================
        # MORE COLOMBIA — 15 adicionales
        # ================================================================
        {
            "key": "mintic-convocatorias",
            "name": "MinTIC Colombia — Convocatorias TIC",
            "base_url": "https://www.mintic.gov.co/portal/inicio/Convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "tic", "innovacion"],
            "allowed_domains": ["mintic.gov.co", "www.mintic.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "minagricultura-convocatorias",
            "name": "MinAgricultura Colombia",
            "enabled": True,
            # Re-pointed 2026-11-22: la home no tiene contenedor de ítems que el
            # conector pueda leer; el listado real está en /convocatorias y cada
            # convocatoria vive en `div.frame-type-ce_card` (header > h2 + link).
            # Medido: 3 candidatos con official_url y sin fecha en el listado.
            "base_url": "https://www.minagricultura.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "agro", "rural"],
            "allowed_domains": ["minagricultura.gov.co", "www.minagricultura.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".frame-type-ce_card", ".ce-card", "article"],
                "title_selectors": ["h2", "h3", "a", ".ce-headline"],
                "link_selectors": [
                    "a[href*='/fileadmin/convocatorias']",
                    "a[href*='convocat']",
                    "a",
                ],
                "content_selectors": [".frame-type-ce_card", ".ce-card", "article", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "minambiente-colombia",
            "name": "MinAmbiente Colombia — Convocatorias",
            "base_url": "https://www.minambiente.gov.co/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ambiental", "sostenibilidad"],
            "allowed_domains": ["minambiente.gov.co", "www.minambiente.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "colciencias-historico",
            "name": "Colciencias — Archivo de Convocatorias",
            "base_url": "https://minciencias.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "becas"],
            "allowed_domains": ["minciencias.gov.co", "www.minciencias.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "icbf-convocatorias",
            "name": "ICBF — Convocatorias y Contratación",
            "base_url": "https://www.icbf.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "social", "infancia"],
            "allowed_domains": ["icbf.gov.co", "www.icbf.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "procolombia-inversion",
            "name": "ProColombia — Oportunidades de Inversión",
            "base_url": "https://investincolombia.com.co/es/buscador-oportunidades-inversion",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "inversion", "negocios"],
            "allowed_domains": ["investincolombia.com.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "camara-comercio-bquilla",
            "name": "Cámara de Comercio de Barranquilla",
            "base_url": "https://www.camarabaq.org.co/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "innovacion"],
            "allowed_domains": ["camarabaq.org.co", "www.camarabaq.org.co"],
            "scraping_frequency": "daily",
        },
        # ================================================================
        # BRAZIL — 10 new sources (biggest LatAm funding ecosystem)
        # ================================================================
        {
            "key": "capes-brasil",
            "name": "CAPES Brasil — Becas y Cooperación",
            "base_url": "https://www.gov.br/capes/pt-br/acesso-a-informacao/acoes-e-programas/bolsas",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "becas", "educacion"],
            "allowed_domains": ["gov.br", "www.gov.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "fapesp-pipe",
            "name": "FAPESP PIPE — Innovación en Pequeñas Empresas",
            "base_url": "https://fapesp.br/pipe/",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "startup", "innovacion"],
            "allowed_domains": ["fapesp.br", "www.fapesp.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "faperj-brasil",
            "name": "FAPERJ Río de Janeiro",
            "enabled": True,
            "base_url": "https://www.faperj.br/?id=28.5.7",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "estadual"],
            "allowed_domains": ["faperj.br", "www.faperj.br"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='convocatoria']",
                    "main a[href*='call']",
                    "main a[href*='edital']",
                    "main a[href*='grant']",
                    "main p",
                    "main li",
                    "section.corpo-interna a[href*='Edital']",
                    "div.tamanho-fonte a[href*='Edital']",
                    "div.tamanho-fonte a[href*='edital']",
                    "section.corpo-interna a[href*='.pdf']",
                ],
                "title_selectors": ["a", "strong", "em", "h2", "h3"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='call']",
                    "a[href*='grant']",
                    "a[href*='Edital']",
                    "a[href*='edital']",
                    "a[href*='.pdf']",
                    "a[href*='id=']",
                    "a",
                ],
                "content_selectors": ["article", "main", "p", "body"],
                "date_labels": [
                    "Submissão de propostas",
                    "Lançamento do edital",
                    "Deadline:",
                    "até",
                ],
                # T12 (2026-11-12): FAPERJ publishes one edital PDF per call and
                # the listing carries no dates. Detail enrichment now reads PDF
                # text (pypdf) so the candidate reaches the vigencia gate dated.
                "detail_enrichment": True,
            },
        },
        {
            "key": "fapemig-brasil",
            "name": "FAPEMIG Minas Gerais",
            "base_url": "https://api.site.fapemig.br/wp-json/fapemig-chamadas-e-editais/v1/chamadas?status=aberta",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "estadual"],
            "allowed_domains": ["fapemig.br", "www.fapemig.br", "api.site.fapemig.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "inct-brasil",
            "name": "INCT Brasil — Institutos de Ciencia y Tecnología",
            "base_url": "https://www.gov.br/cnpq/pt-br/chamadas/abertas-para-submissao",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "investigacion"],
            "allowed_domains": ["gov.br", "www.gov.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "anp-brasil",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "name": "ANP Brasil — Investigación en Energía",
            "base_url": "https://www.gov.br/anp/pt-br/assuntos/tecnologia-meio-ambiente/pesquisa-desenvolvimento-inovacao",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "energia", "investigacion"],
            "allowed_domains": ["gov.br", "anp.gov.br"],
            "scraping_frequency": "daily",
        },
        # ================================================================
        # MORE INTERNATIONAL — 15 new sources
        # ================================================================
        {
            "key": "undp-funding",
            "name": "UNDP — Funding Opportunities",
            "base_url": "https://procurement-notices.undp.org/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "financiamiento", "desarrollo"],
            "allowed_domains": ["undp.org", "www.undp.org", "procurement-notices.undp.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["a.vacanciesTableLink.vacanciesTable__row"],
                "title_selectors": ["div.vacanciesTable__cell:first-child span"],
                "link_selectors": ["a", "."],
                "content_selectors": ["main", ".view_negotiation", "body"],
                "date_labels": ["Deadline:"],
                "detail_enrichment": True,
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            },
        },
        {
            "key": "ford-foundation-grants",
            "name": "Ford Foundation — Grants",
            "base_url": "https://www.fordfoundation.org/work/our-grants/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "filantropia", "social"],
            "allowed_domains": ["fordfoundation.org", "www.fordfoundation.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "rockefeller-foundation",
            "name": "Rockefeller Foundation — Grants",
            "base_url": "https://www.rockefellerfoundation.org/grants/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "filantropia", "innovacion"],
            "allowed_domains": ["rockefellerfoundation.org", "www.rockefellerfoundation.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='residency-program'], a[href*='big-bets-fellowships'], a[href*='/convenings/']"
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Deadline:", "Closing date:", "Applications:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mozilla-foundation",
            "name": "Mozilla Foundation — Grants",
            "base_url": "https://foundation.mozilla.org/en/what-we-fund/awards/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "internet", "innovacion"],
            "allowed_domains": ["foundation.mozilla.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "interamerican-foundation",
            "name": "IAF — Inter-American Foundation Grants",
            "base_url": "https://iaf.gov/grants/",
            "country": "United States",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo", "comunitario"],
            "allowed_domains": ["iaf.gov", "www.iaf.gov"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["article"],
                "title_selectors": ["h2", "h2 a", "h3 a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main", ".entry-content"],
                "date_labels": ["Deadline:", "Application Deadline:", "Due:"],
                "detail_enrichment": True,
            },
        },
        {
            "key": "global-environment-facility",
            "name": "GEF — Global Environment Facility",
            "base_url": "https://www.thegef.org/who-we-are/funding",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "ambiental", "sostenibilidad"],
            "allowed_domains": ["thegef.org", "www.thegef.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "green-climate-fund",
            "name": "GCF — Green Climate Fund",
            "base_url": "https://www.greenclimate.fund/access-funding",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "clima", "sostenibilidad"],
            "allowed_domains": ["greenclimate.fund", "www.greenclimate.fund"],
            "scraping_frequency": "daily",
        },
        {
            "key": "aecid-espana",
            "name": "AECID España — Cooperación Española",
            "enabled": True,
            "base_url": "https://www.aecid.es/inicio",
            "country": "Spain",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "desarrollo"],
            "allowed_domains": [
                "aecid.es",
                "www.aecid.es",
                "aecid.gob.es",
                "www.aecid.gob.es",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".cardNoticiaHome",
                    ".contCardNoticia",
                    ".contenidoCard",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3", "img"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='/w/']",
                    "a[href*='beca']",
                    "a[href*='subvenc']",
                    "a",
                ],
                "content_selectors": [
                    ".cardNoticiaHome",
                    ".contCardNoticia",
                    "article",
                    "main",
                ],
                "date_labels": ["Deadline:", "Plazo:", "Cierre:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "giz-alemania",
            "name": "GIZ Alemania — Licitaciones",
            "base_url": "https://www.giz.de/en/partner/funding",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "desarrollo"],
            "allowed_domains": ["giz.de", "www.giz.de", "ausschreibungen.giz.de"],
            "scraping_frequency": "daily",
        },
        {
            "key": "sida-sweden",
            "name": "SIDA Suecia — Research Cooperation",
            "base_url": "https://www.sida.se/en/for-partners/calls-and-announcements",
            "country": "Sweden",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "investigacion"],
            "allowed_domains": ["sida.se", "www.sida.se"],
            "scraping_frequency": "daily",
        },
        {
            "key": "norad-norway",
            "name": "NORAD Noruega — Grants",
            "base_url": "https://www.norad.no/en/for-partners/guides-and-tools/calls-for-proposals2/",
            "country": "Norway",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "desarrollo"],
            "allowed_domains": ["norad.no", "www.norad.no"],
            "scraping_frequency": "daily",
        },
        {
            "key": "danida-denmark",
            "name": "DANIDA Dinamarca — Research Grants",
            "base_url": "https://um.dk/en/danida/calls-for-proposals/",
            "country": "Denmark",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "cooperacion", "investigacion"],
            "allowed_domains": ["um.dk", "www.um.dk"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".js-dynamic-list-module article",
                    ".js-dynamic-list-module li",
                    ".js-dynamic-list-module .dynamic-list__item",
                    ".dynamic-list__item",
                    "main article",
                    "main li",
                ],
                "title_selectors": ["h2 a", "h3 a", "h2", "h3", "a"],
                "link_selectors": ["a[href]"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "force_render": True,
                "wait_selector": ".js-dynamic-list-module",
            },
        },
        {
            "key": "eu-funding-portal-international",
            "name": "EU Funding Portal — Subvenciones Internacionales",
            "base_url": "https://eufundingportal.eu/es/programa-cultural--social-y-deportivo./subvenciones-no-comunitarias/",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "funding", "cooperacion", "internacional"],
            "allowed_domains": ["eufundingportal.eu"],
            "scraping_frequency": "daily",
        },
        {
            "key": "darwin-initiative",
            "name": "Darwin Initiative — UK Government Grants",
            "base_url": "https://www.darwininitiative.org.uk/how-to-apply/",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "biodiversity", "conservation", "environment"],
            "allowed_domains": ["darwininitiative.org.uk"],
            "scraping_frequency": "daily",
        },
        {
            "key": "eureka-network-biotech",
            "name": "Eureka Network — Biotech Call September 2026",
            # Apagada 2026-11-22 (triaje): la URL sembrada es una campaña
            # puntual (septiembre 2026) y el listado de eurekanetwork.org está
            # detrás de Cloudflare managed challenge (403 también con curl_cffi
            # y en el navegador). No es recuperable con selectores.
            "enabled": False,
            "base_url": "https://www.eurekanetwork.org/programmes-and-calls/network-projects/biotech-call-september-2026/",
            "country": "Multinational",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "biotech", "research", "innovation", "eureka"],
            "allowed_domains": ["eurekanetwork.org"],
            "scraping_frequency": "daily",
        },
        {
            "key": "findeter-convocatorias",
            "name": "Findeter Convocatorias",
            "base_url": "https://www.findeter.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "contratacion", "infraestructura"],
            "allowed_domains": ["findeter.gov.co", "www.findeter.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/convocatorias/']",
                    "article a[href*='convocatoria']",
                    "main a[href*='convocatoria']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='/convocatorias/']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Fecha de cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "erc-calls",
            "name": "ERC — European Research Council Calls",
            "base_url": "https://api.tech.ec.europa.eu/search-api/prod/rest/search",
            "country": "European Union",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "research", "europe", "erc"],
            "allowed_domains": ["ec.europa.eu", "europa.eu"],
            "scraping_frequency": "daily",
        },
        {
            "key": "cost-open-calls",
            "name": "COST — Open Calls for Research Networks",
            "base_url": "https://www.cost.eu/wp-json/wp/v2/pages",
            "country": "European Union",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "research", "cooperation", "europe"],
            "allowed_domains": ["cost.eu", "www.cost.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "throttle_max_per_day": 5,
                "throttle_note": "022 throttle: low-yield, weekly",
            },
        },
        {
            "key": "caricom-procurement",
            "name": "CARICOM — Tenders and Procurement",
            "base_url": "https://caricom.org/tenders/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["tenders", "procurement", "caribbean"],
            "allowed_domains": ["caricom.org", "www.caricom.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article a[href]",
                    "h2 a",
                    "h3 a",
                    ".post-title a",
                    "a[href*='tender']",
                    "main a[href*='caricom.org']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='tender']", "a[href*='procurement']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing:", "Due:"],
                "detail_enrichment": False,
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            },
        },
        {
            "key": "ascun-convocatorias",
            "name": "ASCUN Colombia — Convocatorias",
            "enabled": False,
            "base_url": "https://ascun.org.co/wp-json/wp/v2/posts",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "educacion", "cooperacion"],
            "allowed_domains": ["ascun.org.co", "www.ascun.org.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "throttle_max_per_day": 5,
                "throttle_note": "022 throttle: 352 opps 0.9% close, 91-char noise; allowlist bypass via enabled flag",
            },
        },
        {
            "key": "uniandes-investigacion",
            "name": "Universidad de los Andes — Convocatorias",
            "base_url": "https://www.uniandes.edu.co/sitemap.xml",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "investigacion", "academia"],
            "allowed_domains": ["uniandes.edu.co", "www.uniandes.edu.co"],
            "scraping_frequency": "daily",
        },
        # ================================================================
        # GLOBAL HIGH-VOLUME — 028
        # ================================================================
        {
            "key": "usa-gov-challenges",
            "name": "USA.gov Active Challenges",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://www.usa.gov/find-active-challenge",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["challenges", "innovation", "federal"],
            "allowed_domains": ["usa.gov", "www.usa.gov"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["li.navigation__item.child", ".usa-card"],
                "title_selectors": ["a", "h2", "h3", ".usa-card__heading"],
                "link_selectors": ["a[href*='/challenges/']", "a"],
                "content_selectors": ["li.navigation__item.child", ".usa-card", "main"],
                "date_labels": ["Deadline:", "Closing:", "Due:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fogarty-funding-opps",
            "name": "Fogarty International Center Funding Opportunities",
            "enabled": True,
            "base_url": "https://www.fic.nih.gov/Funding/Pages/Fogarty-Funding-Opps.aspx",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "health", "research", "international"],
            "allowed_domains": ["fic.nih.gov", "www.fic.nih.gov", "grants.nih.gov"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["table tbody tr", "tr"],
                "title_selectors": ["td.fic-award-title a", "td.fic-award-title", "a"],
                "link_selectors": [
                    "td.fic-award-title a",
                    "a[href*='grants.nih.gov']",
                    "a",
                ],
                "content_selectors": ["tr", "table", "main"],
                "date_labels": ["Due Date", "Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "embo-fellowships",
            "name": "EMBO Fellowships and Career Support",
            "enabled": True,
            "base_url": "https://www.embo.org/funding/fellowships-grants-and-career-support/",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "fellowships", "research", "life-sciences"],
            "allowed_domains": ["embo.org", "www.embo.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["main li", "main article", "article"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='/funding/fellowships-grants-and-career-support/']",
                    "a",
                ],
                "content_selectors": ["main", "article", "li"],
                "date_labels": ["Deadline:", "Closing date:", "Applications:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "msca-funding",
            "name": "Marie Skłodowska-Curie Actions Funding",
            "enabled": True,
            "base_url": "https://api.tech.ec.europa.eu/search-api/prod/rest/search",
            "country": "European Union",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "fellowships", "research", "horizon"],
            "allowed_domains": [
                "api.tech.ec.europa.eu",
                "marie-sklodowska-curie-actions.ec.europa.eu",
                "ec.europa.eu",
                "rea.ec.europa.eu",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "open-society-grants",
            "name": "Open Society Foundations Grants",
            "enabled": True,
            "base_url": "https://www.opensocietyfoundations.org/grants",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "fellowship", "civil-society"],
            "allowed_domains": [
                "opensocietyfoundations.org",
                "www.opensocietyfoundations.org",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["li.m-cardsList__item", ".a-grantsCard"],
                "title_selectors": [".a-grantsCard__title", "h2", "a"],
                "link_selectors": ["a.a-grantsCard", "a[href*='/grants/']", "a"],
                "content_selectors": [
                    "li.m-cardsList__item",
                    ".a-grantsCard",
                    "main",
                ],
                "date_labels": ["DEADLINE:", "Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "who-tdr-grants",
            "name": "WHO TDR Grants",
            # Apagada 2026-11-22 (triaje): tdr.who.int/grants es una landing;
            # las convocatorias abiertas viven en el portal eTDR (Salesforce
            # Experience Cloud, SPA). No se recupera con selectores: requiere
            # descubrir el endpoint/Aura del portal y un conector propio.
            "enabled": False,
            "base_url": "https://tdr.who.int/grants",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "health", "research", "who"],
            "allowed_domains": [
                "tdr.who.int",
                "who.int",
                "www.who.int",
                "who.my.site.com",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".list-view--item", "article", "main li"],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": [
                    "a[href*='grant']",
                    "a[href*='fellowship']",
                    "a[href*='etdr']",
                    "a",
                ],
                "content_selectors": [".list-view--item", "article", "main"],
                "date_labels": ["Deadline:", "Closing:", "Due:"],
                "detail_enrichment": False,
            },
        },
        # ================================================================
        # PLAN COMPLETION — 030 (remaining expansion ~15%)
        # ================================================================
        {
            "key": "adaptation-fund-apply",
            "name": "Adaptation Fund — Apply for Funding",
            # Apagada 2026-11-22 (auditoría de captura): el sitio no publica
            # convocatorias con plazo; es un hub de financiamiento continuo para
            # entidades acreditadas (Project/Readiness/Innovation Funding), sin
            # "deadline" en ninguna de sus páginas. El config caía a `main a` y
            # capturaba navegación (AF at COP21, Accreditation Panel...): 44
            # oportunidades sin fecha, todas ruido. Sus filas se archivaron.
            "enabled": False,
            "base_url": "https://www.adaptation-fund.org/apply-funding/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "climate", "adaptation"],
            "allowed_domains": ["adaptation-fund.org", "www.adaptation-fund.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".wp-block-navigation-item",
                    "main li",
                    "main a",
                ],
                "title_selectors": ["a", "span"],
                "link_selectors": [
                    "a[href*='/apply-funding/']",
                    "a[href*='grant']",
                    "a",
                ],
                "content_selectors": ["main", "li", ".entry-content"],
                "date_labels": ["Deadline:", "Closing:", "Due:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "unicef-venture-fund",
            "name": "UNICEF Venture Fund",
            "enabled": True,
            "base_url": "https://www.unicefventurefund.org/apply-funding",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "innovation", "venture", "unicef"],
            "allowed_domains": [
                "unicefventurefund.org",
                "www.unicefventurefund.org",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".call-application-banner",
                    ".call_title",
                    "article",
                    "main",
                ],
                "title_selectors": [".call_title", "h2", "h3", "a"],
                "link_selectors": ["a[href*='/call/']", "a"],
                "content_selectors": [
                    ".call-application-banner",
                    "article",
                    "main",
                ],
                "date_labels": ["Deadline:", "Closing:", "Open until:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "volkswagenstiftung-funding",
            "name": "Volkswagen Foundation — Funding Portfolio",
            "enabled": True,
            "base_url": "https://www.volkswagenstiftung.de/en/our-funding-portfolio",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "funding", "volkswagen"],
            "allowed_domains": [
                "volkswagenstiftung.de",
                "www.volkswagenstiftung.de",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".list-item-grant",
                    "li.list-grant__item",
                    "article",
                ],
                "title_selectors": ["h2", "h3", "h4", "a"],
                "link_selectors": [
                    "a[href*='funding-offer']",
                    "a[href*='/funding/']",
                    "a",
                ],
                "content_selectors": [
                    ".list-item-grant",
                    "article",
                    "main",
                ],
                "date_labels": [
                    "Deadline:",
                    "Closing:",
                    "Application deadline:",
                ],
                "detail_enrichment": False,
            },
        },
        {
            "key": "sdde-bogota-convocatorias",
            "name": "SDDE Bogotá — Convocatorias",
            "enabled": True,
            "base_url": "https://desarrolloeconomico.gov.co/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo-economico", "bogota"],
            "allowed_domains": [
                "desarrolloeconomico.gov.co",
                "www.desarrolloeconomico.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                # Row-first: medido 2026-11-23, con "td" primero el contenedor
                # era la celda sin la fecha (0/50 con fecha); con la fila
                # primero, 43/50 parsean cierre. La fecha del listado es vieja
                # en su mayoría y la vigencia la cierra; el resto queda None.
                "list_selectors": ["table tbody tr", "td", "main li", "main p"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='documento']",
                    "a[href*='convocatoria']",
                    "a",
                ],
                "content_selectors": ["td", "tr", "main", "article"],
                # Medido 2026-11-23: las filas declaran el cierre como
                # "Fecha de postulación hasta el 19 de enero de 2027" o
                # "La fecha límite de postulación es el ...". Las etiquetas
                # viejas no matcheaban y 44 activas quedaron sin fecha. Una
                # fecha sin año ("hasta el 20 de diciembre") no se inventa:
                # queda None.
                "date_labels": [
                    "Fecha de postulación hasta el",
                    "Fecha de postulación del",
                    "La fecha límite de postulación es el",
                    "Fecha límite de postulación",
                    "Cierre:",
                    "Deadline:",
                    "Hasta:",
                ],
                # La fecha vive en la fila; no caminar a la tabla (una fila sin
                # año tomaba prestada la fecha de una fila hermana).
                "date_within_container": True,
                "detail_enrichment": False,
            },
        },
        {
            "key": "eafit-becas-financiacion",
            "name": "EAFIT — Becas y Financiación",
            "enabled": True,
            "base_url": "https://www.eafit.edu.co/becas-y-financiacion",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "financiacion", "educacion"],
            "allowed_domains": ["eafit.edu.co", "www.eafit.edu.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".cards-cuadradas",
                    ".ct-card-perfiles",
                    "article",
                    "main",
                ],
                "title_selectors": [".coh-heading", "h2", "h3", "a"],
                "link_selectors": [
                    "a[href*='/becas-y-financiacion/']",
                    "a",
                ],
                "content_selectors": [".cards-cuadradas", "article", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "hubbog-aceleracion",
            "name": "HubBOG — Programas",
            "enabled": True,
            "base_url": "https://www.hubbog.com/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "aceleradora", "emprendimiento"],
            "allowed_domains": ["hubbog.com", "www.hubbog.com"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".feature-card", ".event-card", "article"],
                "title_selectors": ["a", "h2", "h3", ".text---program-tagline"],
                "link_selectors": [
                    "a[href*='aceleracion']",
                    "a[href*='programa']",
                    "a",
                ],
                "content_selectors": [".feature-card", "article", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "urosario-fondos-concursables",
            "name": "Universidad del Rosario — Fondos e Incentivos",
            "enabled": True,
            "base_url": "https://urosario.edu.co/investigacion-y-extension/apoyo-e-infraestructura/fondos-concursables",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "academia"],
            "allowed_domains": ["urosario.edu.co", "www.urosario.edu.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "div[id*='tab-convocatoria']",
                    ".card-hover-button",
                    ".card-dropdowm",
                    "article",
                ],
                "title_selectors": ["h5", "h4", "h3", "h2", "a"],
                "link_selectors": [
                    "a[href*='fondos-concursables']",
                    "a[href*='convocat']",
                    "a[href*='Servicios']",
                    "a[href*='ncp']",
                    "a[href*='beca']",
                    "a",
                ],
                "content_selectors": [
                    ".card-hover-button",
                    "article",
                    "main",
                ],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "hhmi-programs",
            "name": "HHMI Programs",
            # Apagada 2026-11-22 (triaje): /programs es un índice institucional
            # ("Science We Support", "Eligible Institutions"), no un listado de
            # convocatorias con plazo; sólo producía 3 candidatos basura.
            "enabled": False,
            "base_url": "https://www.hhmi.org/programs",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "fellowships", "hhmi"],
            "allowed_domains": ["hhmi.org", "www.hhmi.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/programs/'][href*='fellow']",
                    "a[href*='/programs/'][href*='scholar']",
                    "a[href*='/programs/'][href*='investigator']",
                    "main a[href*='/programs/']",
                ],
                "title_selectors": ["a", "h2", "h3", "span"],
                "link_selectors": [
                    "a[href*='/programs/']",
                    "a",
                ],
                "content_selectors": ["main", "article", "li", "a"],
                "date_labels": ["Deadline:", "Closing:", "Due:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "idartes-convocatorias",
            "name": "IDARTES — Convocatorias Culturales",
            "enabled": True,
            "base_url": "https://www.idartes.gov.co/es/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cultura", "estimulos", "bogota"],
            "allowed_domains": [
                "idartes.gov.co",
                "www.idartes.gov.co",
                "crea.gov.co",
                "nidos.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/es/convocatorias/estimulos']",
                    "a[href*='/es/convocatorias/']",
                    "a[href*='/convocatorias/']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fundacion-bolivar-davivienda",
            "name": "Fundación Bolívar Davivienda",
            "enabled": True,
            "base_url": "https://www.fundacionbolivardavivienda.org/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "fundacion"],
            "allowed_domains": [
                "fundacionbolivardavivienda.org",
                "www.fundacionbolivardavivienda.org",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='noticia']",
                    "a[href*='programa']",
                    "article",
                    ".card",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main", ".card"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "tecnova-convocatorias",
            "name": "Tecnnova — Magazine de Convocatorias",
            "enabled": True,
            "base_url": "https://tecnnova.org/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "ciencia-tecnologia"],
            "allowed_domains": ["tecnnova.org", "www.tecnnova.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='magazine-de-convocatorias']",
                    "a[href*='magazine-']",
                    "article",
                    "main a",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "creame-oportunidades",
            "name": "Creame — Oportunidades",
            "enabled": True,
            "base_url": "https://www.creame.com.co/oportunidades",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "emprendimiento", "aceleracion"],
            "allowed_domains": ["creame.com.co", "www.creame.com.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["article", ".card", "main li", "main a"],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "uniandes-oportunidades-investigacion",
            "name": "Universidad de los Andes — Oportunidades de Investigación",
            "enabled": True,
            "base_url": "https://investigacioncreacion.uniandes.edu.co/es/oportunidades",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "academia"],
            "allowed_domains": [
                "uniandes.edu.co",
                "investigacioncreacion.uniandes.edu.co",
                "investigaciones.uniandes.edu.co",
                "platypus.uniandes.edu.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='tdr-convocatoria']",
                    "a[href*='convocatoria']",
                    ".card-news",
                    "article",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fontur-programas",
            "name": "FONTUR — Programas Turísticos",
            # Apagada por medición (2026-11-18): El host no responde: timeout de fetch agotado (30s x2) en cada intento.
            "enabled": False,
            "base_url": "https://fontur.com.co/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "turismo", "fontur"],
            "allowed_domains": ["fontur.com.co", "www.fontur.com.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/es/programas/']",
                    "a[href*='/programas/']",
                    "main a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "idartes-pde-portafolio-2026",
            "name": "IDARTES — Convocatorias CultuRed",
            "enabled": True,
            # T12: la pagina de idartes es una SPA sin datos ni fechas en el HTML.
            # El JSON detras trae el cronograma, asi que se consume la API.
            "base_url": "https://fomento.cultured.gov.co/api/convocatorias_publicadas",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "cultura", "estimulos", "bogota"],
            "allowed_domains": [
                "idartes.gov.co",
                "www.idartes.gov.co",
                "cultured.gov.co",
                "sicon.scrd.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["table tr", "tr"],
                "title_selectors": ["td", "a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='cultured.gov.co/detalle/convocatorias']",
                    "a[href*='sicon.scrd.gov.co']",
                    "a",
                ],
                "content_selectors": ["tr", "td", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fondo-mujer-beneficiarias",
            "name": "Fondo Mujer — Convocatorias Beneficiarias",
            "enabled": True,
            "base_url": (
                "https://fondomujer.gov.co/convocatorias-beneficiarias-fondo-mujer-libre-y-productiva/"
            ),
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "mujer", "emprendimiento"],
            "allowed_domains": ["fondomujer.gov.co", "www.fondomujer.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main .card",
                    "main a[href*='convocat']",
                    "main li",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='convocat']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fondo-mujer-proveedores",
            "name": "Fondo Mujer — Convocatorias Proveedores",
            "enabled": True,
            "base_url": "https://fondomujer.gov.co/convocatorias-proveedores/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "mujer", "contratacion"],
            "allowed_domains": ["fondomujer.gov.co", "www.fondomujer.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main .card",
                    "main a[href*='convocat']",
                    "main li",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='convocat']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "bogota-oportunidades",
            "name": "Portal de Oportunidades Bogotá",
            "enabled": True,
            "base_url": "https://bogota.gov.co/servicios/oportunidades-y-apoyos",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["oportunidades", "apoyos", "bogota"],
            "allowed_domains": ["bogota.gov.co", "www.bogota.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    ".views-row",
                    "main .card",
                    "main li a",
                    "main a[href*='servicio']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "cundinamarca-convocatorias",
            "name": "Gobernación de Cundinamarca — Convocatorias",
            "enabled": True,
            "base_url": "https://www.cundinamarca.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cundinamarca"],
            "allowed_domains": ["cundinamarca.gov.co", "www.cundinamarca.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["article", ".views-row", "main a"],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "isa-innovacion",
            "name": "ISA — Innovación",
            "enabled": True,
            "base_url": "https://www.isa.co/es/innovacion/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["innovacion", "energia", "desafios"],
            "allowed_domains": ["isa.co", "www.isa.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                # Temporada de calls: la pausa por vacíos es esperada (medido
                # 2026-11-22: "no open calls"). El auditor la marca estacional.
                "seasonal": True,
                "list_selectors": [
                    "article",
                    ".card",
                    "main a[href*='innova']",
                    "main a[href*='noticia']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "idrd-convocatorias",
            "name": "IDRD — Convocatorias Contractuales",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": (
                "https://www.idrd.gov.co/avisos-de-convocatorias-de-procesos-contractuales-idrd"
            ),
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "deportes", "contratacion", "bogota"],
            "allowed_domains": [
                "idrd.gov.co",
                "www.idrd.gov.co",
                "secop.gov.co",
                "colombiacompra.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    ".views-row",
                    "main li",
                    "table tr",
                    "main a[href*='secop']",
                    "main a[href*='convocat']",
                ],
                "title_selectors": ["h2", "h3", "a", "td"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main", "tr"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "secihti-mexico-ciencias",
            "name": "SECIHTI México — Convocatorias Ciencia y Humanidades",
            "enabled": True,
            "base_url": "https://secihti.mx/convocatoria_categoria/ciencias-y-humanidades/",
            "country": "Mexico",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "humanidades", "mexico"],
            "allowed_domains": ["secihti.mx", "www.secihti.mx", "secihti.gob.mx"],
            "scraping_frequency": "daily",
            "connector_config": {
                # A single call lives at ``/convocatoria/``; the site also
                # publishes ``/convocatoria_categoria/`` indexes and
                # ``/estatus-convocatoria/`` filters. ``href*='convocatoria'``
                # matched all three, so 44 of 50 candidates per scrape were
                # navigation pages and their dates were read off an index.
                # ``href*='/convocatoria/'`` keeps the leaf and drops both
                # aggregator shapes (checked 2026-11-25 against the live
                # listing: 50 candidates / 6 calls before, 10 calls after).
                "list_selectors": [
                    "a[href*='/convocatoria/']",
                    "a[href*='/evento/']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
                # The page's JSON-LD describes the collection, not a call, so
                # embedded extraction emitted the index page itself as an
                # opportunity.
                "embedded_json": False,
            },
        },
        {
            "key": "secihti-mexico-becas-extranjero",
            "name": "SECIHTI México — Becas al Extranjero",
            "enabled": True,
            "base_url": "https://secihti.mx/convocatoria_categoria/becas-al-extranjero/",
            "country": "Mexico",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "posgrado", "mexico"],
            "allowed_domains": ["secihti.mx", "www.secihti.mx", "secihti.gob.mx"],
            "scraping_frequency": "daily",
            "connector_config": {
                # Same defect class as ``secihti-mexico-ciencias``:
                # ``href*='becas-al-extranjero'`` also matches the
                # ``/convocatoria_categoria/becas-al-extranjero/`` index.
                "list_selectors": [
                    "a[href*='/convocatoria/becas-al-extranjero/']",
                    "a[href*='/evento/']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
                "embedded_json": False,
            },
        },
        {
            "key": "segib-noticias",
            "name": "SEGIB — Noticias y Programas Iberoamericanos",
            # Deshabilitada 2026-10-15: trae eventos/foros, cero llamadas;
            # acuerdo sólo-convocatorias.
            "enabled": False,
            "base_url": "https://www.segib.org/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["cooperacion", "iberoamerica", "programas"],
            "allowed_domains": ["segib.org", "www.segib.org"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": [
                    "h2 a",
                    "article",
                    "a[href*='/es/']",
                    "a[href*='programa']",
                    "a[href*='beca']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "oas-scholarships",
            "name": "OAS / OEA — Scholarships",
            "enabled": True,
            "base_url": "https://www.oas.org/en/scholarships/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "scholarships", "oas", "oea"],
            "allowed_domains": ["oas.org", "www.oas.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='Academic_Program']",
                    "a[href*='specaf']",
                    "a[href*='brazil']",
                    "a[href*='ANID-CHILE']",
                    "a[href*='scholarships']",
                    "a[href*='rowefund']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fundacion-carolina-becas",
            "name": "Fundación Carolina — Becas Iberoamericanas",
            "enabled": True,
            "base_url": "https://fundacioncarolina.es/",
            "country": "Spain",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "posgrado", "iberoamerica"],
            "allowed_domains": [
                "fundacioncarolina.es",
                "www.fundacioncarolina.es",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='convocatoria-de-becas']",
                    "a[href*='/formacion/becas']",
                    "a[href*='jovenes-lideres']",
                    "a[href*='mujeres-lideres']",
                    "a[href*='beca']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "clacso-concursos",
            "name": "CLACSO — Concursos y Becas",
            "enabled": True,
            "base_url": "https://www.clacso.org/becas/concursos/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "ciencias-sociales", "clacso"],
            "allowed_domains": ["clacso.org", "www.clacso.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "h2 a",
                    "h3 a",
                    ".post",
                    ".card",
                    "a[href*='becas']",
                    "a[href*='convocat']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "agencia-id-argentina",
            "name": "Agencia I+D+i Argentina",
            "enabled": True,
            "base_url": "https://www.argentina.gob.ar/ciencia/agencia",
            "country": "Argentina",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "investigacion", "argentina"],
            "allowed_domains": ["argentina.gob.ar", "www.argentina.gob.ar"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/noticias/']",
                    "a[href*='convocat']",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "senacyt-panama",
            "name": "SENACYT Panamá — Calendario de Convocatorias",
            "enabled": True,
            "base_url": "https://www.senacyt.gob.pa/convocatoriassenacyt/",
            "country": "Panama",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "ciencia", "panama"],
            "allowed_domains": ["senacyt.gob.pa", "www.senacyt.gob.pa"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "main a",
                    "a[href*='fondos-para']",
                    "a[href*='becas-']",
                    "a[href*='sistema-nacional']",
                    "a[href*='fortalecimiento']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "commonwealth-scholarships",
            "name": "Commonwealth Scholarship Commission — Scholarships",
            "enabled": True,
            "base_url": "https://cscuk.fcdo.gov.uk/scholarships/",
            "country": "United Kingdom",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships", "commonwealth"],
            "allowed_domains": ["cscuk.fcdo.gov.uk", "www.cscuk.fcdo.gov.uk"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "h2 a",
                    "a[href*='/scholarships/']",
                ],
                "title_selectors": ["h2", "a", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "unitar-courses",
            "name": "UNITAR — Courses and Training",
            "enabled": True,
            "base_url": "https://www.unitar.org/courses",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["formacion", "cursos", "diplomacia", "capacitacion"],
            "allowed_domains": ["unitar.org", "www.unitar.org", "event.unitar.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "h2 a",
                    "a[href*='event.unitar.org']",
                    "a[href*='full-catalog']",
                ],
                "title_selectors": ["h2", "a", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Start:", "End:"],
                "detail_enrichment": True,
            },
        },
        {
            "key": "educationusa-scholarships",
            "name": "EducationUSA — Find Financial Aid",
            # Apagada 2026-11-22 (triaje): el sitio está roto. La raíz y
            # /index.html son un bucle de auto-redirect JS y
            # /find-financial-aid responde 403 AccessDenied desde AmazonS3.
            # No hay listado recuperable.
            "enabled": False,
            "base_url": "https://educationusa.state.gov/find-financial-aid",
            "country": "United States",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "financial-aid", "usa"],
            "allowed_domains": ["educationusa.state.gov"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "h3 a",
                    "a[href*='/scholarships/']",
                    "article",
                ],
                "title_selectors": ["h3", "a", "h2"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "iie-programs",
            "name": "IIE — International Scholarships and Programs",
            "enabled": True,
            "base_url": "https://www.iie.org/programs/",
            "country": "United States",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships", "iie"],
            "allowed_domains": ["iie.org", "www.iie.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "h2 a",
                    "a[href*='/programs/']",
                    "article",
                ],
                "title_selectors": ["h2", "a", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "macarthur-programs",
            "name": "MacArthur Foundation — Programs",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://www.macfound.org/programs/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["financiacion", "grants", "foundation"],
            "allowed_domains": ["macfound.org", "www.macfound.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/programs/']",
                    "article",
                    "h2 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mext-scholarships",
            "name": "Study in Japan — MEXT Scholarships",
            "enabled": True,
            "base_url": "https://www.studyinjapan.go.jp/en/planning/scholarship/",
            "country": "Japan",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "mext", "japan"],
            "allowed_domains": ["studyinjapan.go.jp", "www.studyinjapan.go.jp"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='scholarship']",
                    "a[href*='mext']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "worldbank-scholarships",
            "name": "World Bank — Scholarship Programs",
            "enabled": True,
            "base_url": "https://www.worldbank.org/en/programs/scholarships",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "worldbank"],
            "allowed_domains": ["worldbank.org", "www.worldbank.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/programs/scholarships']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "amazon-research-awards",
            "name": "Amazon Science — Research Awards",
            "enabled": True,
            "base_url": "https://www.amazon.science/research-awards",
            "country": "United States",
            "region": "Global",
            "source_type": "html",
            "category": ["financiacion", "research", "awards"],
            "allowed_domains": ["amazon.science", "www.amazon.science"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='research-awards']",
                    "a[href*='call-for']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "nuffic-scholarships",
            "name": "Nuffic — Scholarships Netherlands",
            "enabled": True,
            "base_url": "https://www.nuffic.nl/en/subjects/scholarships",
            "country": "Netherlands",
            "region": "Europe",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships", "netherlands"],
            "allowed_domains": ["nuffic.nl", "www.nuffic.nl"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='scholarship']",
                    "a[href*='mena']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "nz-manaaki-scholarships",
            "name": "New Zealand Manaaki Scholarships",
            "enabled": True,
            "base_url": "https://www.mfat.govt.nz/en/aid-and-development/new-zealand-government-scholarships",
            "country": "New Zealand",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "manaaki", "new-zealand"],
            "allowed_domains": ["mfat.govt.nz", "www.mfat.govt.nz"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='scholar']",
                    "a[href*='manaaki']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "owsd-fellowships",
            "name": "OWSD — PhD and Early Career Fellowships",
            "enabled": True,
            "base_url": "https://owsd.net/career-development/phd-fellowship",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "fellowships", "women-in-science"],
            "allowed_domains": ["owsd.net", "www.owsd.net"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='fellow']",
                    "a[href*='phd']",
                    "article",
                    ".card a",
                    "h2 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "ashoka-fellowship",
            "name": "Ashoka — Fellowship",
            "enabled": True,
            "base_url": "https://www.ashoka.org/en-us/program/ashoka-fellowship",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["formacion", "fellowship", "social-entrepreneurship"],
            "allowed_domains": ["ashoka.org", "www.ashoka.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='fellow']",
                    "a[href*='program']",
                    "article",
                    "h2 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "erc-grants",
            "name": "ERC — Apply for a Grant",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://erc.europa.eu/apply-grant",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["financiacion", "research", "erc", "grants"],
            "allowed_domains": ["erc.europa.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='apply-grant']",
                    "a[href*='starting']",
                    "a[href*='consolidator']",
                    "a[href*='advanced']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "simons-funding",
            "name": "Simons Foundation — Funding Opportunities",
            "enabled": True,
            "base_url": "https://www.simonsfoundation.org/funding-opportunities/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["financiacion", "research", "grants"],
            "allowed_domains": ["simonsfoundation.org", "www.simonsfoundation.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='funding']",
                    "a[href*='rfa']",
                    "a[href*='opportunity']",
                    "article",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "sloan-grants",
            "name": "Alfred P. Sloan Foundation — Grants",
            "enabled": True,
            "base_url": "https://sloan.org/grants/apply",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["financiacion", "research", "grants"],
            "allowed_domains": ["sloan.org", "www.sloan.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                # Convocatorias por temporada: la pausa por 5 vacíos es
                # esperada (medido 2026-11-22: "does not currently have any
                # open calls"). El auditor la trata como estacional, no fallida.
                "seasonal": True,
                "list_selectors": [
                    "a[href*='grant']",
                    "a[href*='open-calls']",
                    "a[href*='apply']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "climateworks-programs",
            "name": "ClimateWorks Foundation — Programs",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://www.climateworks.org/programs/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["financiacion", "climate", "grants"],
            "allowed_domains": ["climateworks.org", "www.climateworks.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/programs/']",
                    "article",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "rhodes-scholarship",
            "name": "Rhodes Scholarship — Apply",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://www.rhodeshouse.ox.ac.uk/apply/",
            "country": "United Kingdom",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships", "rhodes"],
            "allowed_domains": ["rhodeshouse.ox.ac.uk", "www.rhodeshouse.ox.ac.uk"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='scholar']",
                    "a[href*='apply']",
                    "a[href*='selection']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "knight-hennessy-scholars",
            "name": "Knight-Hennessy Scholars — Admission",
            # Retirada 2026-11-23: el listado siembra navegación y páginas de
            # programa (menú, "Programs", "Admission"), no convocatorias con
            # plazo: 186 activas con 1 sola fecha y ~140 filas nuevas/día.
            "enabled": False,
            "base_url": "https://knight-hennessy.stanford.edu/admission",
            "country": "United States",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships"],
            "allowed_domains": ["knight-hennessy.stanford.edu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='admission']",
                    "a[href*='apply']",
                    "a[href*='scholar']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "gates-cambridge",
            "name": "Gates Cambridge Scholarship — Apply",
            "enabled": True,
            "base_url": "https://www.gatescambridge.org/apply/",
            "country": "United Kingdom",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships"],
            "allowed_domains": ["gatescambridge.org", "www.gatescambridge.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='apply']",
                    "a[href*='scholar']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "acumen-fellowship",
            "name": "Acumen Academy — Fellowship",
            "enabled": True,
            "base_url": "https://acumen.org/fellowship/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["formacion", "fellowship", "social-impact"],
            "allowed_domains": ["acumen.org", "www.acumen.org", "acumenacademy.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='fellow']",
                    "a[href*='acumenacademy']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "vliruos-scholarships",
            "name": "VLIR-UOS — Scholarships",
            "enabled": True,
            "base_url": "https://www.vliruos.be/en/scholarships",
            "country": "Belgium",
            "region": "Europe",
            "source_type": "html",
            "category": ["becas", "formacion", "scholarships"],
            "allowed_domains": ["vliruos.be", "www.vliruos.be"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='scholar']",
                    "a[href*='fund']",
                    "a[href*='get-funded']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "twas-opportunities",
            "name": "TWAS — Opportunities",
            "enabled": True,
            "base_url": "https://twas.org/opportunities",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["becas", "financiacion", "fellowships", "research"],
            "allowed_domains": ["twas.org", "www.twas.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/opportunity']",
                    "a[href*='fellow']",
                    "a[href*='grant']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "schmidt-sciences",
            "name": "Schmidt Sciences — Opportunities",
            "enabled": True,
            "base_url": "https://www.schmidtsciences.org/opportunities",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["financiacion", "research", "grants"],
            "allowed_domains": ["schmidtsciences.org", "www.schmidtsciences.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='opport']",
                    "a[href*='fund']",
                    "a[href*='program']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "echoing-green-fellowship",
            "name": "Echoing Green — Fellowship",
            "enabled": True,
            "base_url": "https://echoinggreen.org/fellowship/",
            "country": "United States",
            "region": "Global",
            "source_type": "html",
            "category": ["formacion", "fellowship", "social-entrepreneurship"],
            "allowed_domains": ["echoinggreen.org", "www.echoinggreen.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='fellow']",
                    "a[href*='apply']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mincultura-sinac-dashboard",
            "name": "MinCultura SINAC — Dashboard de Convocatorias",
            "enabled": True,
            "base_url": "https://sistemaconvocatorias.mincultura.gov.co/dashboard",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cultura", "estimulos", "sinac"],
            "allowed_domains": [
                "sistemaconvocatorias.mincultura.gov.co",
                "mincultura.gov.co",
                "www.mincultura.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='verConvocatoria']",
                    "[class*=card] a[href*='verConvocatoria']",
                ],
                "title_selectors": ["a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a", "[class*=card]"],
                "date_labels": [
                    "Fecha de cierre:",
                    "Cierre:",
                    "Fecha de apertura:",
                ],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mincultura-sinac-portafolios",
            "name": "MinCultura SINAC — Portafolios y Programas",
            "enabled": True,
            "base_url": "https://sistemaconvocatorias.mincultura.gov.co/portafolios",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cultura", "portafolios", "sinac"],
            "allowed_domains": [
                "sistemaconvocatorias.mincultura.gov.co",
                "mincultura.gov.co",
                "www.mincultura.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["a[href*='/programas/']"],
                "title_selectors": ["a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:", "Fecha de cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mincultura-sinac-avisos",
            "name": "MinCultura SINAC — Avisos Informativos",
            "enabled": True,
            "base_url": "https://sistemaconvocatorias.mincultura.gov.co/avisosinformativos",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "cultura", "avisos", "sinac"],
            "allowed_domains": [
                "sistemaconvocatorias.mincultura.gov.co",
                "mincultura.gov.co",
                "www.mincultura.gov.co",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "h2 a",
                    "h3 a",
                    "a[href*='aviso']",
                    "a[href*='informativ']",
                    "a[href*='beca']",
                    "main a",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Fecha de cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "idt-experiencias-2026",
            "name": "IDT Bogotá — Experiencias Turísticas 2026",
            "enabled": True,
            "base_url": "https://www.idt.gov.co/convocatoria-experiencias-bogota-2026",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "turismo", "bogota", "idt"],
            "allowed_domains": ["idt.gov.co", "www.idt.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='.pdf']",
                    "a[href*='convocat']",
                    "a[href*='experienc']",
                    "h1",
                    "h2",
                ],
                "title_selectors": ["a", "h1", "h2"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "idt-noticias",
            "name": "IDT Bogotá — Noticias y Oportunidades",
            # Deshabilitada 2026-10-15 (dictamen E13): raspa el noticiero del IDT
            # y sus notas caían en turismo; acuerdo: sólo se reportan convocatorias.
            # IDT sigue cubierto por idt-experiencias-2026 (convocatoria real).
            "enabled": False,
            "base_url": "https://www.idt.gov.co/noticias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["turismo", "noticias", "bogota", "idt"],
            "allowed_domains": ["idt.gov.co", "www.idt.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "h2 a",
                    "h3 a",
                    "a[href*='noticia']",
                    "a[href*='convocat']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "finagro-lec-2026",
            "name": "FINAGRO — Líneas Especiales de Crédito 2026",
            "enabled": True,
            "base_url": "https://www.finagro.com.co/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["financiacion", "agro", "credito", "finagro"],
            "allowed_domains": ["finagro.com.co", "www.finagro.com.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='linea']",
                    "a[href*='credito']",
                    "a[href*='lec']",
                    "a[href*='.pdf']",
                    "h2 a",
                    "h3 a",
                    "main a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "finagro-beneficiarios",
            "name": "FINAGRO — Productos para Beneficiarios",
            "enabled": True,
            "base_url": "https://www.finagro.com.co/beneficiarios",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["financiacion", "agro", "credito", "finagro"],
            "allowed_domains": ["finagro.com.co", "www.finagro.com.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='credito']",
                    "a[href*='linea']",
                    "a[href*='incentivo']",
                    "a[href*='garant']",
                    "h2 a",
                    "h3 a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "moore-grant-opportunities",
            "name": "Gordon and Betty Moore Foundation — Grant Opportunities",
            "enabled": True,
            "base_url": "https://www.moore.org/grant-opportunities",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "science", "conservation", "innovation"],
            "allowed_domains": ["moore.org", "www.moore.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".program-sub-items a",
                    "a[href*='initiative-strategy-detail']",
                    "main a[href*='initiative']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='initiative-strategy-detail']",
                    "a",
                ],
                "content_selectors": ["main", "li", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mitacs-programs",
            "name": "Mitacs Programs",
            "enabled": True,
            "base_url": "https://www.mitacs.ca/en/programs",
            "country": "Canada",
            "region": "North America",
            "source_type": "html",
            "category": ["research", "innovation", "internships", "mitacs"],
            "allowed_domains": ["mitacs.ca", "www.mitacs.ca"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [".loop-program", ".loop-item"],
                "title_selectors": ["h2", "h3", "h4", "a"],
                "link_selectors": [
                    "a[href*='/our-programs/']",
                    "a[href*='program']",
                    "a",
                ],
                "content_selectors": [".loop-program", "article", "main"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "templeton-funding-areas",
            "name": "John Templeton Foundation — Funding Areas",
            "enabled": True,
            "base_url": "https://www.templeton.org/funding-areas",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "science", "templeton"],
            "allowed_domains": ["templeton.org", "www.templeton.org", "portal.templeton.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/funding-areas/']",
                    ".grant-page-teaser",
                    "article",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='/funding-areas/']", "a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "mellon-grant-programs",
            "name": "Mellon Foundation — Grant Programs",
            "enabled": True,
            "base_url": "https://www.mellon.org/grant-programs",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "arts", "humanities", "mellon"],
            "allowed_domains": ["mellon.org", "www.mellon.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "[class*='grantmakingAreasGrid_card']",
                    "[class*='landing_landingCard']",
                ],
                "title_selectors": ["h2", "h3", "h4", "a"],
                "link_selectors": ["a[href*='/grant-programs/']", "a"],
                "content_selectors": [
                    "[class*='grantmakingAreasGrid_card']",
                    "article",
                    "main",
                ],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "humboldt-sponsorship-programmes",
            "name": "Alexander von Humboldt Foundation — Sponsorship Programmes",
            "enabled": True,
            "base_url": "https://www.humboldt-foundation.de/en/apply/sponsorship-programmes",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["becas", "research", "fellowships", "humboldt"],
            "allowed_domains": [
                "humboldt-foundation.de",
                "www.humboldt-foundation.de",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".article-teaser",
                    "a[href*='/en/apply/sponsorship-programmes/humboldt-']",
                    "a[href*='/en/apply/sponsorship-programmes/alexander-']",
                ],
                "title_selectors": [".article-teaser__headline", "h2", "h3", "a"],
                "link_selectors": ["a[href*='sponsorship-programmes']", "a"],
                "content_selectors": [".article-teaser", "main", "article"],
                "date_labels": ["Deadline:", "Closing:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "boell-scholarships",
            "name": "Heinrich Böll Foundation — Scholarships",
            "enabled": True,
            "base_url": "https://www.boell.de/en/applying-scholarship",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["becas", "scholarships", "boell"],
            "allowed_domains": [
                "boell.de",
                "www.boell.de",
                "stipendium.boell.de",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "main a[href*='stipend']",
                    "main a[href*='scholar']",
                    "main a[href*='application']",
                    "main a[href*='.pdf']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Deadline:", "Closing:", "Application:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "fes-studienfoerderung",
            "name": "Friedrich-Ebert-Stiftung — Studienförderung",
            "enabled": True,
            "base_url": "https://www.fes.de/studienfoerderung",
            "country": "Germany",
            "region": "Europe",
            "source_type": "html",
            "category": ["becas", "scholarships", "fes"],
            "allowed_domains": ["fes.de", "www.fes.de"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    ".teaser",
                    ".ce-teaser",
                    "main a[href*='stipend']",
                    "main a[href*='bewerb']",
                ],
                "title_selectors": [".teaser-content-title", "h2", "h3", "a"],
                "link_selectors": [
                    "a[href*='stipend']",
                    "a[href*='bewerb']",
                    "a[href*='foerder']",
                    "a",
                ],
                "content_selectors": [".teaser", "main", "article"],
                "date_labels": ["Frist:", "Deadline:", "Bewerbung:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "pronabec-becas",
            "name": "PRONABEC — Becas y Créditos",
            "enabled": True,
            "base_url": "https://www.pronabec.gob.pe/concursos-becas-creditos/",
            "country": "Peru",
            "region": "LatAm",
            "source_type": "html",
            "category": ["becas", "educacion", "pronabec"],
            "allowed_domains": ["pronabec.gob.pe", "www.pronabec.gob.pe"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "main a[href*='beca']",
                    "article a",
                    "li a",
                    ".card a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='beca']",
                    "a[href*='credito']",
                    "a",
                ],
                "content_selectors": ["main", "article", "li"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "world-bank-procurement",
            "name": "World Bank Procurement Notices",
            "enabled": True,
            "base_url": "https://search.worldbank.org/api/v2/procnotices",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["procurement", "development", "world-bank"],
            "allowed_domains": [
                "search.worldbank.org",
                "projects.worldbank.org",
                "worldbank.org",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "developmentaid-tenders",
            "name": "DevelopmentAid Tenders",
            "enabled": True,
            "base_url": "https://www.developmentaid.org/tenders_sitemap.xml",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["tenders", "development", "procurement"],
            "allowed_domains": ["developmentaid.org", "www.developmentaid.org"],
            "scraping_frequency": "daily",
        },
        # Specialized connectors previously orphaned — re-enabled in 029.
        {
            "key": "innovamos-fid",
            "name": "Innovamos — Fondo para la Innovación en el Desarrollo",
            "enabled": True,
            "base_url": "https://www.innovamos.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "desarrollo"],
            "allowed_domains": ["innovamos.gov.co", "www.innovamos.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "innovamos-global-innovation-fund",
            "name": "Innovamos — Global Innovation Fund",
            "enabled": True,
            "base_url": "https://www.innovamos.gov.co/convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "fondos"],
            "allowed_domains": ["innovamos.gov.co", "www.innovamos.gov.co"],
            "scraping_frequency": "daily",
        },
        {
            "key": "finep-brasil",
            "name": "FINEP Brasil — Oportunidades",
            "enabled": True,
            "base_url": "https://www.finep.gov.br/o/c/chamadapublicas?sort=dataDePublicacao:desc",
            "country": "Brazil",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "innovacion", "brasil"],
            "allowed_domains": ["finep.gov.br", "www.finep.gov.br", "legacy.finep.gov.br"],
            "scraping_frequency": "daily",
        },
        {
            "key": "dane-convocatorias",
            "name": "DANE — Convocatorias y contratación",
            # Apagada 2026-11-22 (triaje con pipeline real): la página ya no es
            # un listado de convocatorias, sólo conserva convocatorias laborales
            # de 2015-2016 y requisitos de contratación. No produce oportunidades.
            "enabled": False,
            "base_url": "https://www.dane.gov.co/index.php/component/content/category/275-servicios-al-ciudadano/276-convocatorias-y-contratacion?Itemid=109",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "contratacion", "estadistica"],
            "allowed_domains": ["dane.gov.co", "www.dane.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='convocatoria']",
                    "main a[href*='contratacion']",
                    "main a[href*='contratación']",
                    "main li a",
                    ".item a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='convocatoria']",
                    "a[href*='contratacion']",
                    "a[href*='call']",
                    "a",
                ],
                "content_selectors": ["article", "main", ".item"],
                "date_labels": ["Fecha de cierre:", "Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a.next, a[rel='next']"},
            },
        },
        # ================================================================
        # 039 — EU culture + SICON + Iberian multilateral (8 ConfigurableHtml)
        # ================================================================
        {
            "key": "eu-creative-europe-calls",
            "name": "Creative Europe — Open Calls",
            "enabled": True,
            "base_url": "https://api.tech.ec.europa.eu/search-api/prod/rest/search",
            "country": "European Union",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "culture", "creative europe", "eu funding"],
            "allowed_domains": ["api.tech.ec.europa.eu", "culture.ec.europa.eu", "ec.europa.eu"],
            "scraping_frequency": "daily",
        },
        {
            "key": "eu-eacea-grants",
            "name": "EACEA — EU Grants",
            "enabled": True,
            "base_url": "https://www.eacea.ec.europa.eu/grants_en",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "education", "culture", "eacea", "eu funding"],
            "allowed_domains": ["eacea.ec.europa.eu", "ec.europa.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    ".ecl-card",
                    "main a[href*='grant']",
                    "a[href*='grant']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='grant']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing:", "Deadline date:"],
                "detail_enrichment": True,
                "pagination": {
                    "type": "next_link",
                    "selector": "a[rel='next'], a.ecl-pagination__next",
                },
            },
        },
        {
            "key": "eu-culture-moves-europe",
            "name": "Culture Moves Europe — Mobility Grants",
            "enabled": True,
            "base_url": "https://culture.ec.europa.eu/creative-europe/creative-europe-culture-strand/culture-moves-europe",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "culture", "mobility", "artists"],
            "allowed_domains": ["culture.ec.europa.eu", "ec.europa.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='call']",
                    "a[href*='culture-moves']",
                    "section a",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='call']", "a[href*='culture-moves']", "a"],
                "content_selectors": ["article", "main", "section"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": True,
                "pagination": {"type": "next_link", "selector": "a[rel='next']"},
            },
        },
        {
            "key": "sicon-bogota-estimulos",
            "name": "CultuRed Bogotá — Convocatorias y estímulos (ex SICON)",
            "enabled": False,
            # SICON dejó de ser el canal oficial: su portada es un aviso que
            # redirige a CultuRed. La API pública de CultuRed se descubrió en el
            # bundle de la SPA y se midió desde producción el 2026-11-22
            # (3 registros, todos cerrados; 0 abiertos hoy). El conector
            # `cultured.CulturedBogotaConnector` filtra estados cerrados y
            # emite las convocatorias cuando se publiquen. Se conserva la clave
            # para no romper historial ni dedup.
            "base_url": "https://fomento.cultured.gov.co/api/convocatorias_publicadas",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["convocatorias", "cultura", "estimulos", "bogota", "cultured"],
            "allowed_domains": [
                "cultured.gov.co",
                "www.cultured.gov.co",
                "fomento.cultured.gov.co",
            ],
            "scraping_frequency": "daily",
        },
        {
            "key": "ibermedia-convocatorias",
            "name": "Programa Ibermedia — Convocatorias",
            "enabled": True,
            "base_url": "https://www.programaibermedia.com/convocatorias/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "audiovisual", "cine", "ibermedia", "cultura"],
            "allowed_domains": ["programaibermedia.com", "www.programaibermedia.com"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='convocatoria']",
                    "a[href*='convocatoria']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='convocatoria']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Fecha límite:", "Deadline:"],
                "detail_enrichment": True,
                "pagination": {"type": "next_link", "selector": "a.next, a[rel='next']"},
            },
        },
        {
            "key": "ibermusicas-convocatorias",
            "name": "Ibermúsicas — Convocatorias",
            "enabled": True,
            "base_url": "https://ibermusicas.org/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "musica", "cultura", "ibermusicas"],
            "allowed_domains": ["ibermusicas.org", "www.ibermusicas.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='convocatoria']",
                    "a[href*='convocatoria']",
                    "a[href*='call']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='convocatoria']", "a[href*='call']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Fecha límite:", "Deadline:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next']"},
            },
        },
        {
            "key": "erasmus-plus-opportunities",
            "name": "Erasmus+ — Opportunities for Organisations",
            "enabled": True,
            "base_url": "https://erasmus-plus.ec.europa.eu/opportunities/opportunities-for-organisations",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "education", "mobility", "erasmus", "eu funding"],
            "allowed_domains": ["erasmus-plus.ec.europa.eu", "ec.europa.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='opportunit']",
                    "a[href*='opportunit']",
                    ".ecl-card",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='opportunit']", "a[href*='erasmus']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": True,
                "pagination": {
                    "type": "next_link",
                    "selector": "a[rel='next'], a.ecl-pagination__next",
                },
            },
        },
        # ================================================================
        # 040 — Japan / US health-biotech / Africa-national (8 ConfigurableHtml)
        # ================================================================
        {
            "key": "jsps-kakenhi-grants",
            "name": "JSPS KAKENHI Grants-in-Aid",
            "enabled": True,
            "base_url": "https://www.jsps.go.jp/english/e-grants/",
            "country": "Japan",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "kakenhi", "japan"],
            "allowed_domains": ["jsps.go.jp"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='grant']",
                    "main a[href*='kakenhi']",
                    "main a[href*='fellowship']",
                    "main a[href*='fellow']",
                    "main li a",
                    "div.ww-text a[href*='grants01'], div.ww-text a[href*='lsrp'], div.ww-text a[href*='multi-year_fund']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='grant']",
                    "a[href*='kakenhi']",
                    "a[href*='fellowship']",
                    "a[href*='fellow']",
                    "a",
                ],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "jsps-fellowships",
            "name": "JSPS Fellowships for Research",
            "enabled": True,
            "base_url": "https://www.jsps.go.jp/english/e-fellow/",
            "country": "Japan",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "fellowships", "japan"],
            "allowed_domains": ["jsps.go.jp"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='fellow']",
                    "main a[href*='fellowship']",
                    "main a[href*='grant']",
                    "main a[href*='kakenhi']",
                    "main li a",
                    "div.ww-text a[href*='/e-fellow/e-']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": [
                    "a[href*='fellow']",
                    "a[href*='fellowship']",
                    "a[href*='grant']",
                    "a",
                ],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "rwjf-grants-funding",
            "name": "Robert Wood Johnson Foundation — Grants & Funding",
            "enabled": True,
            "base_url": "https://www.rwjf.org/en/grants.html",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "health", "funding", "rwjf"],
            "allowed_domains": ["rwjf.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "main a[href*='grant']",
                    "main a[href*='funding']",
                    "article",
                    "main li a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='grant']", "a[href*='funding']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "czi-science-grants",
            "name": "Chan Zuckerberg Initiative — Science Grants",
            "enabled": True,
            "base_url": "https://chanzuckerberg.com/grants-ventures/grants/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "science", "research", "czi"],
            "allowed_domains": ["chanzuckerberg.com"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["main a[href*='grant']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='grant']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "kellogg-foundation-grants",
            "name": "W.K. Kellogg Foundation — Grants",
            "enabled": True,
            "base_url": "https://www.wkkf.org/grantseekers/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "foundation", "kellogg"],
            "allowed_domains": ["wkkf.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["main a[href*='grant']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='grant']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "hewlett-foundation-grants",
            "name": "William and Flora Hewlett Foundation — Grants",
            "enabled": True,
            "base_url": "https://hewlett.org/grants/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "foundation", "hewlett"],
            "allowed_domains": ["hewlett.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["main a[href*='grant']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='grant']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "carnegie-foundation-grants",
            "name": "Carnegie Corporation — Grants",
            "enabled": True,
            "base_url": "https://www.carnegie.org/grants/",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "foundation", "carnegie"],
            "allowed_domains": ["carnegie.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["main a[href*='grant']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='grant']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Application deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "nrf-south-africa-bursaries",
            "name": "NRF South Africa — Bursaries & Funding",
            "enabled": True,
            "base_url": "https://www.nrf.ac.za/bursaries/",
            "country": "South Africa",
            "region": "Africa",
            "source_type": "html",
            "category": ["grants", "bursaries", "funding", "south africa", "nrf"],
            "allowed_domains": ["nrf.ac.za"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "main a[href*='bursary']",
                    "main a[href*='bursaries']",
                    "main a[href*='funding']",
                    "article",
                    "main li a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='bursary']", "a[href*='funding']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing date:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "fontagro-convocatorias",
            "name": "FONTAGRO — Convocatorias I+D+i agroalimentaria",
            "enabled": False,
            "base_url": "https://fontagro.org/es/iniciativas/convocatorias",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["grants", "research", "agro", "innovation", "fontagro"],
            "allowed_domains": ["fontagro.org"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": ["main a[href*='convocatoria']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='convocatoria']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Fecha de cierre:", "Deadline:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "fundacion-biodiversidad-convocatorias",
            "name": "Fundacion Biodiversidad — Buscador de convocatorias",
            "enabled": False,
            "base_url": "https://fundacion-biodiversidad.es/buscador-de-convocatorias/",
            "country": "Spain",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "biodiversity", "environment", "subvenciones"],
            "allowed_domains": ["fundacion-biodiversidad.es"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": ["main a[href*='convocatoria']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='convocatoria']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Fecha fin:", "Plazo:", "Cierre:", "Deadline:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "eu-life-calls-cinea",
            "name": "EU LIFE (CINEA) — Calls for proposals",
            "enabled": False,
            "base_url": "https://cinea.ec.europa.eu/life-calls-proposals-2026_en",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "climate", "biodiversity", "environment", "life"],
            "allowed_domains": ["cinea.ec.europa.eu"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": [
                    "main a[href*='call']",
                    "main a[href*='proposal']",
                    "article",
                    "main li a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='call']", "a[href*='proposal']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline date:", "Deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "biodiversa-calls",
            "name": "Biodiversa+ — Joint calls for biodiversity research",
            "enabled": False,
            "base_url": "https://www.biodiversa.eu/research-funding/upcoming-calls",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "biodiversity", "biodiversa"],
            "allowed_domains": ["biodiversa.eu"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": ["main a[href*='call']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='call']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline", "Submission deadline:", "Cierre:"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "fondo-accion-convocatorias",
            "name": "Fondo Accion — Convocatorias ambientales Colombia",
            "enabled": False,
            "base_url": "https://fondoaccion.org/convocatorias/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["grants", "environment", "convocatorias", "colombia"],
            "allowed_domains": ["fondoaccion.org"],
            "scraping_frequency": "weekly",
            "connector_config": {
                "list_selectors": ["main a[href*='convocatoria']", "article", "main li a"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a[href*='convocatoria']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Cierre:", "Fecha de cierre:", "Convocatoria cerrada"],
                "detail_enrichment": False,
                "pagination": {"type": "next_link", "selector": "a[rel='next'], a.next"},
            },
        },
        {
            "key": "mincit-avisos-convocatorias",
            "name": "MinCIT — Avisos de Convocatorias",
            "enabled": True,
            "base_url": "https://www.mincit.gov.co/temas-interes/avisos-convocatorias",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "avisos", "mincit"],
            "allowed_domains": ["mincit.gov.co", "www.mincit.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["a[href*='/temas-interes/avisos-convocatorias/']"],
                "title_selectors": ["a", "h2", "h3", "h4"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Cierre:", "Hasta:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "eu-tourism-platform-calls",
            "name": "EU Tourism Platform — Funding Calls",
            "enabled": True,
            "base_url": "https://transition-pathways.europa.eu/tourism/funding-and-support/funding-calls",
            "country": "European Union",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "tourism", "eu", "funding"],
            "allowed_domains": ["transition-pathways.europa.eu"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": ["a[href*='/tourism/funding-calls/']"],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Deadline:", "Cierre:", "Closing date:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "un-tourism-villages",
            "name": "UN Tourism — Best Tourism Villages",
            "enabled": True,
            "base_url": "https://tourism-villages.unwto.org/en/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["convocatorias", "tourism", "un", "rural"],
            "allowed_domains": ["tourism-villages.unwto.org"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='/en/the-initiative']",
                    "a[href*='/en/upgrade']",
                    "a[href*='smapply.io']",
                ],
                "title_selectors": ["a", "h1", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article"],
                "date_labels": ["Deadline:", "deadline", "Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "bogota-desarrollo-economico",
            "name": "Alcaldía de Bogotá — Desarrollo Económico",
            "enabled": False,
            "base_url": "https://bogota.gov.co/mi-ciudad/desarrollo-economico",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo-economico", "bogota"],
            "allowed_domains": ["bogota.gov.co", "www.bogota.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "a[href*='/mi-ciudad/desarrollo-economico/']",
                    "a[href*='convocat']",
                    "a[href*='oportun']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a"],
                "content_selectors": ["article", "main", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "bogota-cultura-recreacion",
            "name": "Alcaldía de Bogotá — Cultura, Recreación y Deporte",
            "enabled": False,
            "base_url": "https://bogota.gov.co/mi-ciudad/cultura-recreacion-y-deporte",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["cultura", "recreacion", "deporte", "bogota"],
            "allowed_domains": ["bogota.gov.co", "www.bogota.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='convocat']",
                    "a[href*='estimulo']",
                    "a[href*='cultura']",
                    "h2 a",
                    "h3 a",
                    "article",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "a"],
                "date_labels": ["Cierre:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "medellin-desarrollo-economico",
            "name": "Alcaldía de Medellín — Desarrollo Económico",
            "enabled": False,
            "base_url": "https://www.medellin.gov.co/es/secretaria-desarrollo-economico/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo-economico", "medellin"],
            "allowed_domains": ["medellin.gov.co", "www.medellin.gov.co"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='sala-de-prensa/noticias']",
                    "a[href*='convoca']",
                    "a[href*='banco-de-oportunidades']",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:", "Hasta:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "eurimages-council-europe",
            "name": "Eurimages — Council of Europe Cinema Fund",
            "enabled": False,
            "base_url": "https://www.coe.int/en/web/eurimages",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "cinema", "coproduction", "culture", "eurimages"],
            "allowed_domains": ["coe.int", "www.coe.int"],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "article",
                    "main a[href*='eurimages']",
                    "a[href*='eurimages']",
                    "a[href*='call']",
                ],
                "title_selectors": ["h2", "h3", "a"],
                "link_selectors": ["a[href*='eurimages']", "a[href*='call']", "a"],
                "content_selectors": ["article", "main"],
                "date_labels": ["Deadline:", "Closing date:", "Cierre:"],
                "detail_enrichment": True,
                "pagination": {"type": "next_link", "selector": "a[rel='next']"},
            },
        },
        {
            "key": "camara-bucaramanga-programas",
            "name": "Cámara de Comercio de Bucaramanga — Programas",
            "enabled": False,
            "base_url": "https://www.camaradirecta.com/programas-para-empresarios/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "empresarios", "camara-comercio"],
            "allowed_domains": [
                "camaradirecta.com",
                "www.camaradirecta.com",
                "proveedores.camaradirecta.com",
            ],
            "scraping_frequency": "daily",
            "connector_config": {
                "list_selectors": [
                    "a[href*='programas-para-empresarios/']",
                    "main a",
                    "article a",
                ],
                "title_selectors": ["a", "h2", "h3"],
                "link_selectors": ["a"],
                "content_selectors": ["main", "article", "a"],
                "date_labels": ["Cierre:", "Deadline:"],
                "detail_enrichment": False,
            },
        },
        {
            "key": "caf-convocatorias",
            "name": "CAF Convocatorias",
            "base_url": "https://www.caf.com/es/trabaja-con-nosotros/convocatorias/",
            "country": "International",
            "region": "LatAm",
            "source_type": "html",
            "category": ["convocatorias", "desarrollo", "turismo"],
            "allowed_domains": ["caf.com", "www.caf.com"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-16): render-first con Chromium,
            # 12 candidatos y 12 con close_date (RE-SET → 2026-11-21). El sitio
            # está detrás de Imperva y omite el certificado intermedio, por eso
            # necesita navegador; httpx solo degrada a [].
            # Caveat: www.caf.com sirve robots.txt detrás del WAF (shell, no
            # texto), así que la política de rastreo no es verificable por
            # máquina; se asume la página pública de convocatorias con 1
            # petición diaria.
            "enabled": True,
        },
        {
            "key": "ungm-notices",
            "name": "UNGM Notices",
            "base_url": "https://www.ungm.org/public/Notice",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["procurement", "united-nations", "tenders"],
            "allowed_domains": ["ungm.org", "www.ungm.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-16): GET del listado + POST al
            # buscador ("/Public/Notice/Search") con el antiforgery token; 3
            # páginas de 15 avisos revisadas, close_date parseado en todas.
            # robots.txt legible (200 text/plain) y no prohíbe /public/Notice
            # ni /Public/Notice/Search. Sin navegador: HTTP plano alcanza.
            "enabled": True,
        },
        {
            "key": "adb-business-opportunities",
            "name": "ADB Business Opportunities",
            "base_url": ("https://www.adb.org/business/project-procurement/business-opportunities"),
            "country": "International",
            "region": "Asia",
            "source_type": "html",
            "category": ["procurement", "tenders", "development-bank"],
            "allowed_domains": ["adb.org", "www.adb.org"],
            "scraping_frequency": "daily",
            # DISABLED — motivo verificado (2026-11-16): la landing del ADB no
            # publica avisos; el listado real (/projects/tenders) lo pinta un
            # widget React de SearchStax que sólo monta cuando el contenedor
            # entra en viewport. Con navegador y scroll: 12 avisos activos con
            # deadline (p. ej. 11 Jan 2027). Con render_page_html (sin scroll):
            # 0 bloques en 30s, medido. HTTP plano: 403 Cloudflare en todas las
            # rutas, robots.txt incluido (con navegador sí se lee y no prohíbe
            # /projects/tenders).
            # Habilitada por decisión del usuario (2026-11-17) aun sabiendo que
            # hoy rinde 0: `adb.org` responde 403 de Cloudflare **también al
            # navegador** (captura HAR: 1×403 en el listado y 0 llamadas a
            # SearchStax), así que el widget nunca monta. Con 5 corridas vacías
            # el auto-pause la apaga sola.
            # Apagada por decisión del usuario (2026-11-17): Cloudflare da
            # 403 también al navegador, así que el widget nunca monta y la
            # fuente rinde 0. Ver L9 en el documento del feature.
            "enabled": False,
        },
        {
            "key": "afdb-current-solicitations",
            "name": "AfDB Current Solicitations",
            "base_url": (
                "https://www.afdb.org/en/about-us/corporate-procurement/"
                "procurement-notices/current-solicitations"
            ),
            "country": "International",
            "region": "Africa",
            "source_type": "html",
            "category": ["procurement", "tenders", "development-bank"],
            "allowed_domains": ["afdb.org", "www.afdb.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-16): render-first con Chromium,
            # 18 solicitudes en la página 1, 18 con close_date (01-Dec-2026,
            # 25-Nov-2026, …). Cloudflare da 403 al HTTP plano (robots.txt
            # incluido); con navegador el robots.txt se lee y no prohíbe el
            # path. Declara Crawl-delay: 10 → una sola petición por corrida,
            # cadencia diaria. httpx sólo degrada a [].
            "enabled": True,
        },
        {
            "key": "grantconnect-au",
            "name": "GrantConnect (Australia)",
            "base_url": "https://www.grants.gov.au/",
            "country": "Australia",
            "region": "Oceania",
            "source_type": "html",
            "category": ["grants", "government", "australia"],
            "allowed_domains": ["grants.gov.au", "www.grants.gov.au"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): GET /Go/List devuelve 200
            # (138.031 bytes) con 15 tarjetas article[role=article] y 15 fichas
            # /Go/Show?GoUuid=…, orden por defecto "Close Date & Time
            # ascending" (121 registros, 9 páginas; se piden 2 = 30 fechas más
            # próximas). HTTP plano alcanza, sin navegador. robots.txt legible
            # (200 text/plain, 152 bytes) y sólo prohíbe /Search/*, /Reports/*
            # y /admin*: ni /Go/List ni /Go/Show quedan cubiertos.
            "enabled": True,
        },
        {
            "key": "canada-research-calendar",
            "name": "Canada Research Funding Calendar",
            "base_url": (
                "https://www.canada.ca/en/research-coordinating-committee/program-calendar.html"
            ),
            "country": "Canada",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "canada"],
            "allowed_domains": [
                "canada.ca",
                "www.canada.ca",
                "nserc-crsng.canada.ca",
                "sshrc-crsh.canada.ca",
                "www.nserc-crsng.gc.ca",
                "www.researchnet-recherchenet.ca",
            ],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): render-first con Chromium,
            # 200 y tabla #dataset-filter con 66 filas. El HTTP plano NO recibe
            # respuesta de Akamai desde esta red: el TLS termina bien y el
            # servidor no devuelve un byte (curl 000, httpx ReadTimeout),
            # tampoco en robots.txt, así que la política no es verificable por
            # máquina. En CI sin Chromium el conector degrada a [] (nunca a
            # candidatos inventados).
            # Remedido 2026-11-22: curl_cffi (fingerprint chrome) recibe 200
            # estático con la tabla SSR (41.969 bytes) y parse_html devuelve 59
            # candidatos, 37 con cierre. El fetch es estático-first: el slot
            # único de Playwright queda para el respaldo. Confirmado desde el
            # host de producción: mismos 41.969 bytes y 66 filas.
            "enabled": True,
        },
        {
            "key": "icetex-snibce",
            "name": "ICETEX SNIBCE — Becas y Créditos",
            "base_url": "https://snibce.icetex.gov.co/",
            "country": "Colombia",
            "region": "LatAm",
            "source_type": "api",
            "category": ["becas", "creditos-educativos", "colombia"],
            "allowed_domains": ["snibce.icetex.gov.co"],
            "scraping_frequency": "daily",
            # DISABLED — decisión pendiente de un humano, no un defecto del
            # conector. Fetch verificado en vivo (2026-11-17): el SPA no sirve
            # ofertas en el HTML; su API interna (GET
            # /SNIBCE_API/api/homesnibce/offers_active_search?PageSize=200,
            # contrato tomado del propio JS del sitio: assets/js/environment.js
            # + search-results.js) responde 200 text/plain con total=17 ofertas
            # vigentes y 17 con offer_validity_until parseado. Ficha:
            # offers.html?offer=<id_offers>.
            # Caveat medido: robots.txt (200 text/plain, 203 bytes) prohíbe
            # /api/ entre otros. La regla es de prefijo y NO alcanza el path
            # servido (/SNIBCE_API/api/…), pero el dueño está pidiendo
            # explícitamente dejar su API fuera del rastreo: se deja apagada
            # hasta que el usuario decida. Encender = enabled: True.
            "enabled": False,
        },
        {
            "key": "untourism-startups",
            "name": "ONU Turismo — Retos y Competiciones Startup",
            "base_url": ("https://www.untourism.int/es/onu-turismo-competiciones-startup"),
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["turismo", "startups", "innovacion", "competiciones"],
            "allowed_domains": ["untourism.int", "www.untourism.int"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): GET del listado devuelve 200
            # (174.206 bytes) con las tarjetas div.paragraph--paragraph-cards
            # agrupadas por año; el bloque del año más nuevo (2026) trae 5
            # competiciones con ficha en untourism.int (/es/node/<id> y
            # /es/onu-turismo-competiciones-startup/<slug>). El listado no
            # publica cierres: close_date=None + marca close-date-unknown.
            # robots.txt legible (200 text/plain, endurecido de Drupal) y no
            # cubre el path del listado ni /es/node/<id>. Sin navegador.
            "enabled": True,
        },
        {
            "key": "terra-viva-grants",
            "name": "Terra Viva Grants",
            # Transporte = feed WordPress (no el HTML del tema). Verificado en
            # vivo 2026-11-17: 200 application/rss+xml, 31.858 bytes, 10 items
            # y 10/10 con cierre parseado desde content:encoded
            # ("the deadline is 15 November 2026").
            "base_url": "https://www.terravivagrants.org/feed/",
            "country": "International",
            "region": "Global",
            "source_type": "rss",
            "category": ["grants", "funding", "international"],
            "allowed_domains": ["terravivagrants.org", "www.terravivagrants.org"],
            "scraping_frequency": "daily",
            # robots.txt legible (200 text/plain, 329 bytes): sólo prohíbe
            # wp-content/uploads/wc-*, /*?add-to-cart= y /wp-admin/ (con
            # Allow: /wp-admin/admin-ajax.php). /feed/ no está cubierto.
            "enabled": True,
        },
        {
            "key": "opportunity-desk",
            "name": "Opportunity Desk",
            # Transporte = feed WordPress. Verificado en vivo 2026-11-17: 200
            # application/rss+xml, 13.958 bytes, 10 items y 9/10 con cierre en
            # la línea "Deadline: <fecha>" de <description> (el feed no
            # publica content:encoded).
            "base_url": "https://opportunitydesk.org/feed/",
            "country": "International",
            "region": "Global",
            "source_type": "rss",
            "category": ["oportunidades", "becas", "internacional"],
            "allowed_domains": ["opportunitydesk.org", "www.opportunitydesk.org"],
            "scraping_frequency": "daily",
            # robots.txt legible (200 text/plain, 1.248 bytes) SIN directivas de
            # rastreo: sólo comentarios de content signals (search/ai-input/
            # ai-train). No prohíbe ningún path.
            "enabled": True,
        },
        {
            "key": "fundsforngos",
            "name": "fundsforNGOs",
            # Transporte = feed WordPress. Verificado en vivo 2026-11-17: 200
            # application/rss+xml, 49.449 bytes, 25 items (5 con cierre real;
            # 10 son "A Sample Grant Proposal" editoriales que el conector
            # descarta por path /all-proposals/ y por título).
            "base_url": "https://www.fundsforngos.org/feed/",
            "country": "International",
            "region": "Global",
            "source_type": "rss",
            "category": ["grants", "ong", "internacional"],
            "allowed_domains": ["fundsforngos.org", "www.fundsforngos.org"],
            "scraping_frequency": "daily",
            # Caveat medido: la portada está detrás de un managed challenge de
            # Cloudflare (403 "Just a moment..." a HTTP plano Y a Chromium
            # headless real, 44.780 bytes) y robots.txt NO es legible (Cloudflare
            # devuelve el challenge también ahí, 403 HTML), así que la política
            # de rastreo no es verificable por máquina; se asume el feed público
            # de sindicación con una petición diaria. Si el challenge llega al
            # feed, el detector estructural devuelve 0 candidatos y la fuente
            # deja de aportar en vez de romper la corrida.
            "enabled": True,
        },
        {
            "key": "funding-radar",
            "name": "Funding Radar",
            # Transporte = API de datos en bloque del propio sitio, anunciada en
            # su robots.txt y en /data ("Taking the whole list? One request, no
            # key"). Verificado en vivo 2026-11-17: GET /data/soon.json -> 200
            # application/json, 582.583 bytes, 1,05 s, count=224 y 224/224 con
            # deadline. /data/open.json (5.475.000 bytes, 1.194 filas) usa el
            # mismo esquema para el backfill. La portada y /calls son una SPA:
            # 157 KB de HTML sin un solo enlace de detalle.
            "base_url": "https://fundingradar.eu/data/soon.json",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["grants", "funding", "international"],
            "allowed_domains": ["fundingradar.eu", "www.fundingradar.eu"],
            "scraping_frequency": "daily",
            # Política: robots.txt legible (200 text/plain, 734 bytes) es
            # Allow: / con Disallow de /stats, /review, /admin/, /settings/,
            # /subscribe/* y /match/confirm; el endpoint de datos no está
            # cubierto. /licence: la compilación es CC BY-NC 4.0 — "Read it,
            # search it, put it in your own systems. No conditions", con
            # atribución a fundingradar.eu para republicación no comercial; la
            # reutilización comercial o SISTEMÁTICA de la compilación pide
            # contacto previo (contact@s-n-m.eu), y por eso queda anotado como
            # decisión del dueño del producto, no del conector. Cada fila trae
            # source_licence y text_included: sólo se copia resumen/alcance
            # cuando la fila lo autoriza; el resto son hechos + enlace al
            # financiador.
            # Deshabilitada hasta obtener permiso: la compilación es CC BY-NC
            # 4.0 y la licencia pide consultar antes de la reutilización
            # sistemática, que es exactamente este caso (224 filas diarias).
            "enabled": False,
        },
        {
            "key": "grantbite",
            "name": "GrantBite",
            # Transporte = HTML SSR del listado. Verificado en vivo 2026-11-17:
            # GET /en/funding -> 200 text/html 253.560 bytes en 0,7 s con
            # "Results 3970" y 5 tarjetas; ?page=2 y ?page=3 devuelven 5
            # tarjetas distintas desde el servidor (el conector pide 6 páginas =
            # 30 candidatos). /en/coverage, la URL del documento, es marketing
            # (427 KB, 0 convocatorias).
            "base_url": "https://www.grantbite.com/en/funding",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "funding", "international"],
            "allowed_domains": ["grantbite.com", "www.grantbite.com"],
            "scraping_frequency": "daily",
            # Anti-bot (L9) — DISABLED: la ruta no sirve al cliente del
            # proyecto. Medido el mismo minuto (2026-11-17): curl con UA de
            # Chrome -> 200 text/html 253.896 bytes con el listado; httpx (el
            # cliente de fetch_httpx_text) -> 403 de Cloudflare (5.662 bytes,
            # server: cloudflare, "Attention Required! | Cloudflare", 0
            # tarjetas), con UA de Chrome, con cabeceras de navegador completas
            # y sin UA. El discriminador es la huella TLS del cliente. Un
            # navegador real tampoco pasa: Chromium headless y headful (Xvfb)
            # detrás de mitmproxy dan 403 en /en/funding. El conector queda
            # escrito y su parse verificado contra la captura real; hoy
            # fetch() degrada a 0 candidatos y deja el 403 en el log. Encender
            # sólo cuando el cliente del repo reciba el listado.
            # robots.txt (2.042 bytes) sí es legible y permite el listado:
            # sólo prohíbe /private, /home/, /admin/, /api/ y /funding?q=
            # (buscador). El sitio no publica página de términos (/en/terms ->
            # 404).
            "enabled": False,
        },
        {
            "key": "vc4a-programs",
            "name": "VC4A Programs",
            # Transporte = WordPress servido. Verificado en vivo 2026-11-17:
            # GET /programs/ -> 200 text/html 69.753 bytes, 9 tarjetas en dos
            # bloques, y /programs/page/2/ -> 5 tarjetas más (el conector pide
            # las 2 páginas). Fecha de cierre en <time datetime>.
            "base_url": "https://vc4a.com/programs/",
            "country": "International",
            "region": "Africa",
            "source_type": "html",
            "category": ["acceleration", "funding", "africa"],
            "allowed_domains": ["vc4a.com", "www.vc4a.com"],
            "scraping_frequency": "daily",
            # robots.txt legible (147 bytes): sólo prohíbe //wp-admin/ (y bloquea
            # a SemrushBot/AhrefsBot). Los términos del sitio prohíben el
            # descargado automatizado "except for ... non-commercial public
            # archives ... or 'well-behaved' web services/RSS/Atom clients":
            # este conector es 1 corrida diaria de 2 peticiones, sin login y
            # respetando robots.txt. Caveat: el dueño define "well-behaved", así
            # que la fuente se apaga si VC4A lo pide.
            "enabled": True,
        },
        {
            "key": "proposia",
            "name": "PROPOSIA Open Calls",
            "base_url": "https://proposia.ai/open-calls",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "international"],
            "allowed_domains": ["proposia.ai"],
            "scraping_frequency": "daily",
            # DISABLED — robots.txt, no un defecto del conector. Medido en vivo
            # 2026-11-17 (captura HAR con navegador real detrás de mitmproxy):
            # el HTML de /open-calls no trae ni una convocatoria (RSC sólo con
            # FAQ y marketing); el listado lo sirve
            # GET https://proposia.ai/api/open-calls?status=all&page=1&
            # page_size=500 -> 200 application/json 519.838 bytes, total_count
            # 4205, 500 por página, has_next y rows con id/call_id/title/
            # funder_name/deadline_date/status/source_url/slug. Es host propio,
            # pero robots.txt (852 bytes) lo cubre con "Disallow: /api/" (y
            # "Disallow: /*.json$"): el dueño está pidiendo dejar su API fuera
            # del rastreo. Sin ese endpoint no hay datos servidos. Encender =
            # decisión del usuario; si autoriza, el host ya está en
            # allowed_domains y no hay terceros.
            "enabled": False,
        },
        {
            "key": "f6s-programs",
            "name": "F6S Programs",
            "base_url": "https://www.f6s.com/programs",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["accelerators", "startups", "international"],
            "allowed_domains": ["f6s.com", "www.f6s.com"],
            "scraping_frequency": "daily",
            # DISABLED — anti-bot estructural (mismo veredicto que ADB, L9).
            # Medido 2026-11-17: GET /programs devuelve 405 con un shell
            # "Checking your browser" (6.971 bytes, meta captcha-challenge=1,
            # captcha-unavailable=1) tanto a curl como a Chromium real detrás de
            # mitmproxy (HAR de 5,1 MB: 1×405 en el documento, un POST a
            # /v2-captcha?d=www.f6s.com que devuelve un token, y 0 peticiones de
            # datos), y también con navegador headful bajo Xvfb. robots.txt sí
            # es legible (25.485 bytes) y no prohíbe /programs (sólo paths por
            # país: /programs/*afghanistan*, ...): el bloqueo es de la CDN, no
            # de la política. No hay contrato de endpoint que integrar hasta
            # que el sitio sirva la página; reintentar sólo desde otra red.
            "enabled": False,
        },
        {
            "key": "ted-search",
            "name": "TED — Tenders Electronic Daily",
            "base_url": "https://ted.europa.eu/",
            "country": "International",
            "region": "Europe",
            "source_type": "api",
            "category": ["procurement", "tenders", "european-union"],
            "allowed_domains": ["ted.europa.eu", "api.ted.europa.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): POST al Search API
            # documentado (https://docs.ted.europa.eu/api/latest/search.html),
            # 71 avisos en la ventana de 3 días y 71 con deadline parseado.
            # El API es público ("does not require authentication"): NO se envía
            # clave. Si algún día hiciera falta, se configura en
            # connector_config["api_key"] o en la env TED_API_KEY, nunca en
            # código. El portal ted.europa.eu está detrás de AWS WAF (405 +
            # "Human Verification" a toda petición plana, robots.txt incluido),
            # por eso no se scrapea HTML; api.ted.europa.eu responde 404 en
            # robots.txt (host de API, no sitio rastreable).
            "enabled": True,
        },
        {
            "key": "eit-opportunities",
            "name": "EIT Opportunities",
            "base_url": "https://www.eit.europa.eu/our-activities/opportunities",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["innovation", "convocatorias", "european-union"],
            "allowed_domains": ["eit.europa.eu", "www.eit.europa.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): listado Drupal en HTML plano,
            # 10 oportunidades con apertura y cierre (dd/mm/yyyy), 10 con
            # close_date. Sin RSS ni JSON (/rss.xml y /jsonapi responden 404) y
            # sin navegador. robots.txt legible (200 text/plain) y no prohíbe
            # /our-activities/opportunities.
            "enabled": True,
        },
        {
            "key": "een-partnering",
            "name": "EEN Partnering Opportunities",
            "base_url": "https://een.ec.europa.eu/partnering-opportunities",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["partnering", "internationalisation", "european-union"],
            "allowed_domains": ["een.ec.europa.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 10 tarjetas en el listado
            # (585 páginas en total) y la ventana "Term of Validity" de la ficha
            # (17 November 2026 - 17 November 2027) parseada como
            # apertura/cierre. El listado NO publica fecha (sólo antigüedad
            # relativa), así que sin ficha el candidato queda con close_date=None
            # + marca. Sin RSS/JSON de partnering (/rss.xml es el feed
            # corporativo; ?_format=json responde 406). robots.txt legible
            # (200 text/plain, Drupal por defecto) y no prohíbe
            # /partnering-opportunities; una segunda sonda recibió 403 de
            # CloudFront, o sea que el CDN bloquea de forma intermitente.
            # Presupuesto: 1 listado + hasta 10 fichas por corrida.
            "enabled": True,
        },
        {
            "key": "eu-tourism-funding",
            "name": "EU Tourism Funding (DG MOVE)",
            "base_url": "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "turismo", "european-union"],
            "allowed_domains": ["transport.ec.europa.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): la landing del documento no
            # publica convocatorias (92 KB de prosa y enlaces), así que el
            # conector pide la subsección que la propia landing enlaza
            # (/tourism/eu-funding-and-businesses/guide-eu-funding-tourism_en):
            # 8 items con fecha o marca de convocatoria abierta, 6 con close_date
            # (05/11/2026, 18/11/2026, 30/11/2026, 21/09/2027, 23/09/2027,
            # 30/09/2027). Sin RSS (/rss.xml 404) ni navegador. robots.txt
            # legible (200 text/plain) y no prohíbe /tourism/.
            "enabled": True,
        },
        {
            "key": "inpart-campaigns",
            "name": "in-part Connect Campaigns",
            "base_url": "https://www.inpart.io/network/campaigns",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["innovation", "open-innovation", "technology-scouting"],
            "allowed_domains": ["inpart.io", "www.inpart.io"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200 text/html 318.617 bytes en
            # 0,94 s, HTML renderizado en servidor (SvelteKit) con 4 campañas
            # públicas y su cierre ("Closing on Nov 23, 2026"). Sin navegador ni
            # endpoint oculto. robots.txt (546 bytes) sólo prohíbe /admin.
            "enabled": True,
        },
        {
            "key": "halo-science",
            "name": "HALO Open Requests",
            "base_url": "https://www.halo.science/",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["innovation", "technology-sourcing", "open-innovation"],
            "allowed_domains": ["halo.science", "www.halo.science"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): la portada es Webflow de
            # marketing y no lista nada; el marketplace que enlaza se alimenta de
            # GET /requests/marketplace?options={"search_filter":[]} -> 200
            # application/json 428.905 bytes con 611 requests. Contrato medido con
            # navegador real por mitmproxy (carril B). Host propio (sin Algolia ni
            # terceros), sin token ni sesión. deadline y launch_date en ISO con
            # offset; el conector descarta los vencidos. robots.txt (395 bytes) sin
            # Disallow activo.
            "enabled": True,
        },
        {
            "key": "wazoku-innocentive",
            "name": "InnoCentive Challenges (Wazoku)",
            "base_url": "https://www.innocentive.com/challenges/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["innovation", "open-innovation", "challenges"],
            "allowed_domains": ["innocentive.com", "www.innocentive.com"],
            "scraping_frequency": "daily",
            # Desvío documentado: el documento cita www.wazoku.com/innocentive/,
            # que medido en vivo (2026-11-17) es una página de marketing de
            # WordPress sin un solo reto; el listado real es el que esa página
            # enlaza, www.innocentive.com/challenges/ (misma empresa, otro host).
            # www.wazoku.com y www.innocentive.com CORTAN la conexión a clientes
            # HTTP pelados (curl: código 000, SSL_ERROR_SYSCALL tras el handshake,
            # también con --http1.1 y TLS 1.2, robots.txt incluido). Chromium real
            # headless sí recibe 200 y renderiza 15 tarjetas + /page/2/: por eso el
            # conector es render-first, con fallback httpx que degrada a [].
            # robots.txt (177 bytes, leído con navegador) = "User-agent: *" /
            # "Disallow:" sin prohibiciones. Costo: 2 navegaciones por corrida.
            "enabled": True,
        },
        {
            "key": "herox",
            "name": "HeroX Challenges",
            "base_url": "https://www.herox.com/",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["innovation", "challenges", "prizes"],
            "allowed_domains": ["herox.com", "www.herox.com"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): /crowdsourcing-projects es
            # SPA (95.551 bytes sin tarjetas) y el endpoint que la alimenta es del
            # mismo host: GET /async/api-internals/public/challenge/search?page=1
            # &page_size=50&order=popularity&stage=enter -> 200 application/json,
            # count 53 de 682 (stage=enter deja sólo los de envío abierto;
            # page_size se recorta a 50). Contrato descubierto con navegador real
            # por mitmproxy; el fetch plano funciona sin token pese al AWS WAF del
            # sitio. El payload NO publica fecha de cierre (sólo days_left
            # relativo): los candidatos salen con close_date=None + marca
            # close-date-unknown y la fecha la llena el enriquecimiento de detalle.
            # robots.txt (205 bytes) sólo prohíbe afiliados/ordenación y pide
            # Crawl-delay: 1.
            "enabled": True,
        },
        {
            "key": "mit-solve",
            "name": "MIT Solve Challenges",
            "base_url": "https://solve.mit.edu/challenges",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["innovation", "challenges", "social-impact"],
            "allowed_domains": ["solve.mit.edu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el HTML del listado (189.575
            # bytes) NO trae tarjetas; se cargan por Livewire 3. Contrato medido
            # con navegador real por mitmproxy y reproducido con httpx:
            # (1) GET /challenges -> cookies XSRF-TOKEN + mit_solve_session y los
            # atributos wire:snapshot + x-intersect (payload base64 __lazyLoad);
            # (2) POST /livewire/update con X-XSRF-TOKEN -> 200 application/json
            # 26.282 bytes con components[0].effects.html ya renderizado (3 retos
            # abiertos, cierre en el tooltip "Solution Deadline - <fecha>").
            # Sin el header: 419 Page Expired. Host propio, sin terceros ni clave.
            # robots.txt (24 bytes) = "Disallow:" vacío; sitemap.xml publica 115
            # fichas de reto.
            "enabled": True,
        },
        {
            "key": "devpost",
            "name": "Devpost Hackathons",
            "base_url": "https://devpost.com/",
            "country": "International",
            "region": "Global",
            "source_type": "api",
            "category": ["hackathons", "innovation", "software"],
            "allowed_domains": ["devpost.com", "www.devpost.com"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): /hackathons es SPA (151.811
            # bytes sin enlaces) pero Devpost publica el listado en JSON del mismo
            # host: GET /api/hackathons?page=1&status[]=open&per_page=40 -> 200
            # application/json; status[]=open deja 60 de 14.367 y per_page se
            # recorta a 40 (2 páginas). Cierre desde submission_period_dates
            # ("Oct 30 - Dec 04, 2026" / "Nov 11 - 30, 2026"). Las fichas viven en
            # subdominios (kiroween.devpost.com): allowed_domains los cubre por
            # sufijo. robots.txt (198 bytes) sin Disallow para * y /api/ libre.
            "enabled": True,
        },
        {
            "key": "yet2",
            "name": "yet2 Open Projects",
            "base_url": "https://www.yet2.com/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["technology-transfer", "open-innovation", "scouting"],
            "allowed_domains": ["yet2.com", "www.yet2.com"],
            "scraping_frequency": "daily",
            # DISABLED aunque el conector funcione: medido 2026-11-17, la portada y
            # el listado /active-projects/ devuelven 403 "Attention Required!" de
            # Cloudflare a curl Y a Chromium headless (el que usa el pipeline),
            # incluso con Accept: text/markdown y 15 s de espera; sólo pasa un
            # Chromium headful (200, 309.584 bytes). El único canal servido a
            # clientes máquina es GET /llms.txt (200 text/plain 5.638 bytes), que
            # robots.txt autoriza explícitamente con "Allow: /llms.txt": trae 4
            # URLs de proyecto SIN fecha ni premio, mientras el listado bloqueado
            # muestra 5 fichas. El conector parsea ese llms.txt y marca todos los
            # candidatos como close-date-unknown. Encender = decisión del dueño del
            # catálogo (datos parciales y sin fecha), no del conector.
            "enabled": False,
        },
        {
            "key": "anr-france",
            "name": "ANR — Appels à projets (France)",
            "base_url": "https://anr.fr/fr/appels/",
            "country": "France",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "france"],
            "allowed_domains": ["anr.fr", "www.anr.fr"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): GET /fr/appels/ -> 200,
            # 493.707 bytes y 23 tarjetas div.card.appel; 17 con rango numérico
            # dd/mm/aaaa en div.date (p. ej. EP PerMed 16/11/2026 - 25/05/2027).
            # Las 6 pre-annonces sólo publican ventana mes-a-mes -> close_date
            # None + marca close-date-unknown. HTTP plano, sin navegador.
            # robots.txt legible (200, 569 bytes): prohíbe /rss/, /*?q= y las
            # rutas de búsqueda; /fr/appels/ no está cubierto. El feed
            # /rss/?aap se probó y se descarta por dos motivos: robots lo
            # prohíbe y sólo trae pubDate, no el cierre. Ojo con el UA: el WAF
            # corta la conexión TLS con "Chrome/125.0.0.0" (medido 3/3 fallos
            # con 125 y 3/3 OK con 126), por eso el conector fija un UA estable.
            "enabled": True,
        },
        {
            "key": "arc-australia",
            "name": "ARC — Scheme Calendar (Australia)",
            "base_url": "https://www.arc.gov.au/funding-research/ARC_scheme-calendar",
            "country": "Australia",
            "region": "Oceania",
            "source_type": "html",
            "category": ["grants", "research", "australia"],
            "allowed_domains": ["arc.gov.au", "www.arc.gov.au"],
            "scraping_frequency": "daily",
            # ENABLED — decisión del usuario (2026-11-22), no del transporte.
            # curl_cffi con fingerprint de Chrome recibe 200, 122.583 bytes, y
            # el parser devuelve 10 rondas, las 10 con close_date; el
            # ReadTimeout viejo era del httpx plano. Confirmado desde el host de
            # producción (mismos bytes, 14 filas de tabla). Se acepta el bypass
            # del WAF de Akamai aunque robots.txt no sea legible por máquina.
            # arc-australia ya figura en URL_CHECK_UNTRUSTED_SOURCE_KEYS, así
            # que el probe de reachability no anula sus official_url. Las
            # convocatorias abiertas del ARC se publican en GrantConnect
            # (grants.gov.au), ya cubierto por grantconnect-au: este conector
            # aporta el calendario de rondas.
            "enabled": True,
        },
        {
            "key": "cihr-canada",
            "name": "CIHR — Upcoming funding opportunities (Canada)",
            "base_url": "https://cihr-irsc.gc.ca/e/51605.html",
            "country": "Canada",
            "region": "North America",
            "source_type": "html",
            "category": ["health", "research", "grants", "canada"],
            "allowed_domains": ["cihr-irsc.gc.ca"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): GET /e/51605.html -> 200,
            # 17.775 bytes, dos paneles <details> con 13 avisos enlazados a
            # fichas /e/<id>.html del propio dominio. Sin feed: /rss, /rss.xml,
            # /sitemap.xml, /en/rss.xml y /e/rss.xml dan 404. robots.txt legible
            # (200, 371 bytes): prohíbe /cgi-bin/, /web/social_media,
            # /web/secure, /lms/ y dos PDF; /e/ no está cubierto. Caveat: esta
            # página NO publica plazos; los plazos reales viven en ResearchNet
            # (www.researchnet-recherchenet.ca, host de terceros fuera de
            # allowed_domains) y en las fichas son casi siempre mes-año
            # ("April 2027", "Winter 2027"). Medido en las 12 fichas: sólo 2
            # tenían día completo y en ambas extract_close_date devolvía la
            # "Funding Start Date", no el plazo; por eso el conector emite
            # close_date None + marca close-date-unknown en vez de inventar.
            "enabled": True,
        },
        {
            "key": "nwo-netherlands",
            "name": "NWO — Calls for proposals (Netherlands)",
            "base_url": "https://www.nwo.nl/en/calls",
            "country": "Netherlands",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "netherlands"],
            "allowed_domains": ["nwo.nl", "www.nwo.nl"],
            "scraping_frequency": "daily",
            # Acceso intermitente (2026-11-17): la primera sonda dio 403 en todo
            # el host, robots.txt incluido (403 HTML, 239 bytes) con curl y con
            # Chromium; minutos después robots.txt (200, 2.317 bytes, plantilla
            # Drupal) y /en/calls (200, 440.878 bytes, 12 li.list-item)
            # respondieron bien desde la misma red. robots.txt no prohíbe
            # /en/calls (sólo /core/, /profiles/, /admin/, /search/, /user/*,
            # /media/oembed), así que se habilita. Caveat medido: en la página
            # viva las tarjetas publican Status/Budget y ningún plazo (0/12 con
            # fecha), y 9 de 12 están "Closed"; el conector descarta las cerradas
            # y marca el resto close-date-unknown. El plazo, cuando existe, va en
            # div.highlight (span.card__subtitle "Upcoming submission date" /
            # "Closing date"): visible en el snapshot archivado
            # (20260827142053) y soportado por el parser.
            "enabled": True,
        },
        {
            "key": "fct-portugal",
            "name": "FCT — Concursos abertos (Portugal)",
            "base_url": "https://www.fct.pt/concursos/?tab=open",
            "country": "Portugal",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "portugal"],
            "allowed_domains": ["fct.pt", "www.fct.pt"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el listado ?tab=open -> 200,
            # 101.109 bytes y 4 article.calendar; cada ficha /concursos/<slug>
            # trae div.timeline con "04 novembro 2026 (09h) / Abertura de
            # candidaturas" y "20 janeiro 2027 (13h) / Encerramento das
            # candidaturas" (las 4 fichas leídas). El listado NO sirve para el
            # día: lo pinta como imagen (number-N.svg) y sólo publica mes/año. Se
            # probaron /rss (HTML del sitio), /feed, /feed/ y ?feed=rss2 (404) y
            # /wp-json/wp/v2/types: el WordPress no expone tipo de contenido para
            # concursos, así que la API REST no aplica. robots.txt legible (200,
            # 115 bytes): sólo /wp-admin/ y /wp-login.php. Una corrida = 1
            # listado + hasta 8 fichas.
            "enabled": True,
        },
        {
            "key": "aka-finland",
            "name": "Research Council of Finland — Calls for applications",
            "base_url": (
                "https://www.aka.fi/en/research-funding/apply-for-funding/calls-for-applications/"
            ),
            "country": "Finland",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "finland"],
            "allowed_domains": ["aka.fi", "www.aka.fi"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200, 49.424 bytes, 11
            # bloques div.application-box con "Call opens" (div.app-start) y
            # "Call closes" (div.app-end); 10/11 con fecha de cierre real
            # (18 Nov 2026, 30 November 2026, 15 Dec 2026, 10 Jan 2027, …). El
            # único sin día ("Early November (pre-proposals)") sale con
            # close_date None + marca. /rss, /feed, /api/ y ?feed=rss2 dan 404:
            # el sitio sólo publica Sitemap.xml. robots.txt legible (200, 63
            # bytes): "User-agent: *" + "Allow: /". HTTP plano, sin navegador.
            "enabled": True,
        },
        {
            "key": "tubitak-turkey",
            "name": "TÜBİTAK — Duyurular (Türkiye)",
            "base_url": "https://tubitak.gov.tr/tr/rss.xml",
            "country": "Türkiye",
            "region": "Europe",
            "source_type": "rss",
            "category": ["grants", "research", "turkey"],
            "allowed_domains": ["tubitak.gov.tr", "www.tubitak.gov.tr"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): /tr/rss.xml -> 200
            # application/rss+xml, 72.913 bytes y 10 ítems. /tr/rss.xml en la
            # raíz es una página de redirección HTML: hay que seguirla. Las
            # fichas /tr/duyuru/<slug> -> 200 (~70 KB) publican el plazo en el
            # bloque "Çağrı Takvimi": "… için Son Tarih: 27 Ocak 2027 (23.59,
            # TSİ)"; 4/10 ítems con plazo reconocible. Los meses y etiquetas
            # turcas no están en el vocabulario del extractor compartido: el
            # conector traduce mes a ISO y "Son Tarih" a "Deadline" antes de
            # llamar a extract_close_date (normalización, no invención); si no
            # reconoce la fecha deja close_date None + marca. robots.txt legible
            # (200, plantilla Drupal): /tr/rss.xml y /tr/duyuru/ no están
            # cubiertos. Una corrida = 1 feed + hasta 10 fichas.
            "enabled": True,
        },
        {
            "key": "snf-switzerland",
            "name": "SNSF — Open calls (Switzerland)",
            "base_url": "https://www.snf.ch/en/LlLsqrrZVo4EqWui/page/open-calls",
            "country": "Switzerland",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "switzerland"],
            "allowed_domains": ["snf.ch", "www.snf.ch"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el HTTP plano recibe 194 KB
            # de shell SPA sin ni un article.topic-teaser; con Chromium
            # aparecen 7 tarjetas. Render-first, con degradación a [] cuando no
            # hay navegador (CI). /rss, /feed, /en/rss y /en/feed dan 404;
            # /api/sitemap -> 200 (4,7 MB) y robots.txt lo autoriza. robots.txt
            # legible (200, 178 bytes): Allow / con Disallow /api,
            # /media-noindex y /SiteCollectionDocuments; no se usa ningún /api.
            # Caveat: los 7 calls abiertos son rolling — el footer dice
            # "Submission deadline: Anytime" (o "No application necessary"),
            # así que los 7 salen con close_date None + marca close-date-unknown.
            "enabled": True,
        },
        {
            "key": "ncn-poland",
            "name": "NCN — Otwarte konkursy (Poland)",
            "base_url": "https://ncn.gov.pl/",
            "country": "Poland",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "poland"],
            "allowed_domains": ["ncn.gov.pl"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): la portada (200, 66 KB) trae
            # el bloque "Otwarte konkursy" con 8 <li class="call">, cada uno con
            # el enlace /ogloszenia/konkursy/<slug> y la fecha de cierre legible
            # por máquina en <time datetime="2026-12-15T12:00:00Z">. Una sola
            # petición por corrida, a propósito: ncn.gov.pl está detrás de
            # Imperva/Incapsula y cualquier petición posterior que lleve su
            # cookie (visid_incap_*/incap_ses_*) recibe 403 en el cliente
            # compartido (medido: home 200 → ficha 403, con y sin espera de 2 s,
            # con y sin Connection: close; cookie limpia o cliente nuevo → 200).
            # /rss.xml -> 200 pero es el feed de noticias (/aktualnosci/), sin
            # plazos; /ogloszenia-o-konkursach -> 302 a página de error;
            # /konkursy-krajowe es el archivo histórico. robots.txt legible
            # (200, 2 KB, plantilla Drupal): la portada y
            # /ogloszenia/konkursy/ no están cubiertas.
            # Caveat medido el mismo día: después de ~20 peticiones de sondeo,
            # ncn.gov.pl pasó a responder 302 en bucle (50 redirects) y luego 403
            # a cualquier UA desde esta IP; el fetch que valida la fuente (200,
            # 66 KB, 8 <time> con fecha) es anterior a ese bloqueo temporario del
            # WAF. Si en producción la fuente rinde 0 de forma sostenida, el
            # auto-pause la apaga.
            # Remedido 2026-11-22: desde el host de producción httpx recibe 200
            # (67.825 bytes, 9 convocatorias con fecha) y curl_cffi lo mismo;
            # desde otra IP httpx recibe 403 de Imperva y curl_cffi 200. El WAF
            # bloquea por reputación/fingerprint de IP, así que el default queda
            # en httpx y `connector_config.fetch_engine = curl_cffi` es el escape.
            "enabled": True,
        },
        {
            "key": "fnr-luxembourg",
            "name": "FNR — Funding instruments (Luxembourg)",
            "base_url": "https://www.fnr.lu/wp-json/fnr/funding",
            "country": "Luxembourg",
            "region": "Europe",
            "source_type": "api",
            "category": ["grants", "research", "luxembourg"],
            "allowed_domains": ["fnr.lu", "www.fnr.lu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): endpoint REST propio del sitio, 200,
            # application/json, 20,7 KB, 27 instrumentos (3 Open) con 'status',
            # 'deadline' y 'start_date' en dd-mm-aaaa HH:MM. El listado HTML
            # /funding-instruments/ pinta las fechas con Alpine desde este mismo
            # endpoint, por eso no sirve; las 28 fichas sí publican 'Deadline for
            # submissions is ...' pero una peticion al endpoint las sustituye.
            # robots.txt legible (200, 2,6 KB): User-agent * -> Allow: /, con
            # Content-Signal search=yes/ai-train=no/use=reference y bots de IA
            # bloqueados; una peticion diaria con UA de navegador es uso de
            # referencia. /wp-json/ no esta excluido.
            "enabled": True,
        },
        {
            "key": "forskningsradet-norway",
            "name": "Forskningsrådet — Call for proposals (Norway)",
            "base_url": "https://www.forskningsradet.no/en/call-for-proposals/",
            "country": "Norway",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "norway"],
            "allowed_domains": ["forskningsradet.no", "www.forskningsradet.no"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200, 214,6 KB, 33 tarjetas
            # div.proposal, 30 candidatas (se descartan las de estado 'See
            # Result') y 14 con plazo. El plazo va en <time dateTime="20 Jan">
            # + <time dateTime="2027">; las tarjetas 'Open-ended' salen con
            # close_date=None y marca close-date-unknown. /en/calls/, /en/funding/
            # y /en/rss/ -> 404. robots.txt legible (200, 96 bytes): solo /episerver/,
            # /utils/ y */Download.
            "enabled": True,
        },
        {
            "key": "frs-fnrs-belgium",
            "name": "F.R.S.-FNRS — Appels et financements (Belgium)",
            "base_url": "https://www.frs-fnrs.be/fr/financements",
            "country": "Belgium",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "belgium"],
            "allowed_domains": ["frs-fnrs.be", "www.frs-fnrs.be"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): dos peticiones a la vista Drupal con
            # el filtro expuesto 'Statuts' (in_progress + upcoming), 188,4 KB y 12
            # teasers, todos con <time datetime> de Ouverture y Cloture. No se piden
            # fichas: la tarjeta ya trae ambas fechas. robots.txt legible (200,
            # 1,3 KB) con Crawl-delay: 10, por eso la corrida se mantiene en dos
            # peticiones.
            "enabled": True,
        },
        {
            "key": "research-ireland",
            "name": "Research Ireland — Funding (Ireland)",
            "base_url": "https://www.researchireland.ie/funding/",
            "country": "Ireland",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "ireland"],
            "allowed_domains": ["researchireland.ie", "www.researchireland.ie"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200, 211,7 KB, 8 convocatorias en el
            # tabpanel 'Open' del listado Next.js, 4 con dia de cierre. Los
            # ordinales ingleses ('11th January 2027') se normalizan antes de
            # pasarlos al extractor compartido. robots.txt legible (200, 158 bytes):
            # Allow: / salvo /_next/, /api/ y los ficheros RSC.
            "enabled": True,
        },
        {
            "key": "nrf-kenya",
            "name": "NRF Kenya — Grants and Calls feed",
            "base_url": "https://www.nrf.go.ke/category/grants-and-calls/feed/",
            "country": "Kenya",
            "region": "Africa",
            "source_type": "rss",
            "category": ["grants", "research", "kenya"],
            "allowed_domains": ["nrf.go.ke", "www.nrf.go.ke"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200, application/rss+xml, 70,1 KB, 10
            # items, 9 con plazo reconocible ('Deadline: Friday, 6th March 2026').
            # /calls/ -> 404 y /category/grants-and-calls/ no publica plazos, asi que
            # el feed es la via. Se normalizan dia de semana y ordinal. robots.txt
            # legible (200, 114 bytes): solo /wp-admin/.
            "enabled": True,
        },
        {
            "key": "sshrc-canada",
            "name": "SSHRC — Funding opportunities (Canada)",
            "base_url": "https://sshrc-crsh.canada.ca/documents/json/funding/opportunities/opportunities.js",
            "country": "Canada",
            "region": "North America",
            "source_type": "api",
            "category": ["grants", "research", "canada"],
            "allowed_domains": ["sshrc-crsh.canada.ca", "sshrc-crsh.gc.ca", "www.sshrc-crsh.gc.ca"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): 200, application/javascript, 112,4 KB,
            # 38 oportunidades y 97 concursos con 'deadline' ISO. El HTML del
            # listado deja vacio <tbody id="search-tool"> y lo llena searchTool.js
            # importando este modulo, asi que el modulo es el transporte. El host
            # real es sshrc-crsh.canada.ca (www.sshrc-crsh.gc.ca redirige ahi); no
            # hay hosts de terceros. robots.txt legible (200, 5,6 KB): /documents/
            # no esta excluido.
            "enabled": True,
        },
        {
            "key": "aei-spain",
            "name": "AEI — Buscador de convocatorias abiertas (Spain)",
            "base_url": "https://www.aei.gob.es/convocatorias/buscador-convocatorias?status=1",
            "country": "Spain",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "spain"],
            "allowed_domains": ["aei.gob.es", "www.aei.gob.es"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): buscador filtrado por estado, 200,
            # 100,1 KB, 4 convocatorias abiertas, y fichas 200 (~103 KB) con la fila
            # <th>Plazos de solicitud</th> y dos <time datetime> (apertura y cierre).
            # El texto del listado ('Cierre de convocatoria: Mar, 17 - 14:00') no
            # lleva ano y no se usa; el calendario de /convocatorias solo trae el mes
            # en curso. robots.txt legible (200, 1,7 KB, plantilla Drupal).
            "enabled": True,
        },
        {
            "key": "samrc-southafrica",
            "name": "SAMRC — Funding call sheets (South Africa)",
            "base_url": "https://www.samrc.ac.za/funding/self-initiated-research",
            "country": "South Africa",
            "region": "Africa",
            "source_type": "html",
            "category": ["grants", "research", "south-africa"],
            "allowed_domains": ["samrc.ac.za", "www.samrc.ac.za"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): /funding/self-initiated-research (200,
            # 303,2 KB) y /funding/conference-applications (200, 135,6 KB) publican
            # la tabla item-information con Call Name / Opening date / Closing date.
            # No hay indice: /funding/funding, /funding/request-for-applications, la
            # busqueda Drupal y /sitemap.xml (redirige a la portada) no enumeran los
            # nodos funding, por eso la lista de fichas es explicita en el conector.
            # robots.txt legible (200, 2,0 KB, plantilla Drupal).
            "enabled": True,
        },
        {
            "key": "vr-sweden",
            "name": "Vetenskapsrådet — Utlysningar (Sweden)",
            "base_url": "https://www.vr.se/soka-finansiering/utlysningar-och-beslut.html",
            "country": "Sweden",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "sweden"],
            "allowed_domains": ["vr.se", "www.vr.se"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el listado es un portlet Sitevision
            # que pinta la lista desde JS (solo hay <script id="config">), asi que
            # el conector descubre por sitemap: sitemapindex.xml -> sitemap1.xml.gz
            # (200, application/x-gzip, 335 KB, 10.341 URLs, 62 fichas 2026/2027 con
            # lastmod) y pide como maximo 12 fichas ordenadas por lastmod. Cada ficha
            # trae <p class="vignette"> (Oppen/Kommande/Stangd) y <p
            # class="vignetteTag"> con la ventana ('27 oktober - 21 januari 2027').
            # Medido: 11 candidatas, 11 con fecha, 7,1 s. robots.txt legible (200, 582
            # bytes) sin cubrir fichas ni sitemap. Caveat: la corrida hace 14
            # peticiones (indice + sitemap + 12 fichas) y la cobertura depende del
            # lastmod, no de un listado de abiertas.
            "enabled": True,
        },
        {
            "key": "icmr-india",
            "name": "ICMR — Call for proposals (India)",
            "base_url": "https://www.icmr.gov.in/call-for-proposals",
            "country": "India",
            "region": "Asia",
            "source_type": "html",
            "category": ["grants", "research", "health", "india"],
            "allowed_domains": ["icmr.gov.in", "www.icmr.gov.in"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): tabla HTML servida por el sitio, 200,
            # 115,1 KB, 15 filas con Serial Number / Title / Last Date / Link To Apply /
            # Document. La celda 'Last Date' trae el dia ("Dec. 7, 2026") y la columna
            # Document el PDF de la convocatoria en icmr.gov.in/icmrobject/uploads/Call/,
            # que es el official_url. La columna Link To Apply apunta a
            # epms.icmr.org.in (portal de postulacion de terceros): no se usa ni entra
            # en allowed_domains. robots.txt legible (200, 68 bytes): Allow: / sin
            # Crawl-delay. Una peticion por corrida, sin fichas.
            "enabled": True,
        },
        {
            "key": "nrf-korea",
            "name": "NRF Korea — Call for proposal board (South Korea)",
            "base_url": "https://eng.nrf.re.kr/page/62a7fecb-959a-4dcb-80ff-11dcd9913d1e",
            "country": "South Korea",
            "region": "Asia",
            "source_type": "html",
            "category": ["grants", "research", "south-korea"],
            "allowed_domains": ["eng.nrf.re.kr"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el tablero 'Call for proposal' del
            # sitio ingles se sirve dentro de div.omks--table-list (200, 146,7 KB, 10
            # filas por pagina, 45 avisos en 5 paginas); las rutas /page/<uuid> sin
            # query devuelven el shell de la portada (132,3 KB, mismo md5), asi que la
            # unica ruta que renderiza el tablero es este uuid. Caveat 1: robots.txt
            # NO es legible por maquina (/robots.txt -> 404 con cuerpo JSON), la
            # politica no se puede verificar; la corrida se mantiene en una peticion.
            # Caveat 2: el tablero no publica dia de cierre (la unica fecha es la de
            # publicacion y el plazo vive en el PDF adjunto), asi que todo candidato
            # sale con close_date=None + marca close-date-unknown.
            "enabled": True,
        },
        {
            "key": "ies-ed",
            "name": "IES — Funding opportunities (Institute of Education Sciences, US)",
            "base_url": "https://ies.ed.gov/funding",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "education", "united-states"],
            "allowed_domains": ["ies.ed.gov", "www.ies.ed.gov"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): el listado sirve del lado del
            # servidor una tarjeta por RFA FY 2027 (200, 67,5 KB, 5 tarjetas) y cada
            # ficha (200, 36-40 KB) trae el hero con el estado (Open/Closed), el
            # 'Letter of intent due' y el 'Application deadline'. Solo 2 de las 5
            # fichas se declaraban Open. El buscador /funding/grants es un listado
            # dinamico (data-pagetype="dynamic-listing") que se llena desde
            # api.ies.ed.gov y el sitemap apunta a nces.ed.gov, asi que el transporte
            # es el listado + una ficha por tarjeta (maximo 8). robots.txt legible
            # (200, 2,1 KB, plantilla Drupal) sin cubrir /funding/.
            "enabled": True,
        },
        {
            "key": "neh-gov",
            "name": "NEH — Grants search (National Endowment for the Humanities, US)",
            "base_url": "https://www.neh.gov/grants/listing",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "humanities", "research", "united-states"],
            "allowed_domains": ["neh.gov", "www.neh.gov"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): vista Drupal con una tarjeta
            # article.grant-teaser por programa (200, 10,8 KB, 20 tarjetas) y el plazo
            # en div.grant-teaser__date ('Deadline 12/16/26'). El sitio exige
            # cabeceras de navegador: con la User-Agent sola (y con UA +
            # Accept-Language) responde 403 'Access denied'; con Accept,
            # Accept-Language, Accept-Encoding, Sec-Fetch-* y
            # Upgrade-Insecure-Requests responde 200, asi que el conector manda ese
            # conjunto. robots.txt legible (200, 1,5 KB) con Crawl-delay: 300: la
            # corrida se mantiene en UNA peticion.
            "enabled": True,
        },
        {
            "key": "icgeb",
            "name": "ICGEB — Grants and fellowships (International Centre for Genetic Engineering and Biotechnology)",
            "base_url": "https://www.icgeb.org/grants/",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "biotechnology", "international"],
            "allowed_domains": ["icgeb.org", "www.icgeb.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-17): dos archivos WordPress
            # (/grants/ 200, 109,4 KB, 4 fichas; /fellowship/ 200, 117,3 KB, 13 fichas)
            # con los enlaces a las fichas, y fichas (200, 113-125 KB) cuyo parrafo
            # etiquetado trae el plazo: 'Closing Dates for Applications: 30 APRIL
            # 2026' en grants y 'Application Deadlines: 14 August 2026 (EOI) / 30
            # September 2026 (full application)' en fellowships. Con dos plazos el
            # cierre es el ultimo (solicitud completa). Dos peticiones de archivo y
            # como maximo 12 fichas. robots.txt legible (200, 114 bytes): solo
            # /wp-admin/. Caveat: hoy todas las rondas publicadas ya cerraron (30 abril
            # 2026 y 30 septiembre 2026), asi que la corrida se quedara sin
            # candidatos vigentes hasta la proxima ronda.
            "enabled": True,
        },
        {
            "key": "gavi",
            "name": "Gavi — Funding opportunities for civil society organisations (Gavi, the Vaccine Alliance)",
            "base_url": "https://www.gavi.org/our-work/funding-civil-society-organisations/application-guidance",
            "country": "International",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "health", "vaccines", "civil-society", "international"],
            "allowed_domains": ["gavi.org", "www.gavi.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 206,5 KB. El bloque
            # h3#grant ('Latest grant opportunities') trae un div.boxout por llamado con
            # el calendario en li: 'Applications open Tuesday 7 July 2026' /
            # 'Applications close Tuesday 4 August, at 17:00'. La linea de cierre no
            # repite el ano: se toma el de la linea de apertura del mismo llamado. Las
            # licitaciones de suministros van por UNGM (ya cubierto por ungm-notices) y
            # /opportunities, /procurement y /tenders responden 404 (medido), asi que
            # este bloque es el unico listado de convocatorias en el dominio propio.
            # robots.txt legible (200, text/plain, 3.480 bytes): Crawl-delay 20, prohibe
            # /*? (query strings) y /search; la pagina del bloque no lleva query string y
            # el conector hace UNA peticion por corrida. Caveat: hoy el unico llamado
            # publicado cerro el 2026-08-04.
            "enabled": True,
        },
        {
            "key": "elrha",
            "name": "Elrha — Funding opportunities for humanitarian research and innovation",
            "base_url": "https://www.elrha.org/funding-opportunities",
            "country": "United Kingdom",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "research", "humanitarian", "health", "innovation"],
            "allowed_domains": ["elrha.org", "www.elrha.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): listado 200 text/html, 84,0 KB, 6
            # tarjetas div.funding-call-card (la cerrada lleva la clase Webflow extra
            # 'old'); fichas 200, 92-119 KB con el plazo en el par
            # div.single-key-detail etiquetado 'Application deadline' (20 November 2026
            # para el EOI abierto) y el CTA 'This call is closed' oculto con
            # w-condition-invisible mientras el llamado sigue abierto. 1 listado + hasta
            # 8 fichas por corrida. robots.txt legible (200, 66 bytes): Allow: /. Sin WAF.
            # Medición: 1 llamado abierto y 5 cerrados (2022-2024), que no producen
            # candidato.
            "enabled": True,
        },
        {
            "key": "trustafrica",
            "name": "TrustAfrica — Call for proposals",
            "base_url": "https://trustafrica.org/proposals/",
            "country": "Africa",
            "region": "Africa",
            "source_type": "html",
            "category": ["grants", "africa", "civil-society", "democracy", "philanthropy"],
            "allowed_domains": ["trustafrica.org", "www.trustafrica.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): listado 200 text/html, 605,8 KB, 5
            # propuestas en div.grid-col.dmach-grid-item (Divi Machine) y una sola
            # pagina (data-max-page=1); fichas 200, 497-528 KB con el plazo etiquetado en
            # el cuerpo ('The deadline for the applications is April 30, 2026' en la
            # WADF). La REST API esta restringida (401 itsec_rest_api_access_restricted),
            # asi que el listado HTML es la unica via. 1 listado + hasta 10 fichas por
            # corrida. robots.txt legible (200, 163 bytes): solo /wp-admin/. Sin WAF.
            # La fecha de publicacion del post ('Apr 7, 2026') nunca se promueve a cierre.
            "enabled": True,
        },
        {
            "key": "fondation-de-france",
            "name": "Fondation de France — Appels à projets",
            "base_url": "https://www.fondationdefrance.org/fr/appels-a-projets",
            "country": "France",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "france", "philanthropy", "social"],
            "allowed_domains": ["fondationdefrance.org", "www.fondationdefrance.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 208,5 KB, 14 appels
            # (12 con 'Date de dépôt des dossiers'; uno publica dos rondas). El plugin JCH
            # Optimize envuelve el
            # documento completo en template.jchoptimize-reduce-dom__template: el
            # conector lo desenvuelve antes de parsear (sin eso, Lexbor ve 0 tarjetas).
            # Pares etiquetados: 'Date d'ouverture' -> open_date y 'Date de dépôt des
            # dossiers' -> close_date (con dos rondas de deposito el cierre es la ultima).
            # robots.txt legible (200, 459 bytes): prohibe /*?start= (paginacion) y los
            # feeds /*?format=feed&type=rss|atom, asi que se lee SOLO la primera pagina.
            "enabled": True,
        },
        {
            "key": "grand-challenges-canada",
            "name": "Grand Challenges Canada — Apply for funding (open funding opportunities)",
            "base_url": "https://www.grandchallenges.ca/apply-for-funding/",
            "country": "Canada",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "health", "climate", "innovation", "international"],
            "allowed_domains": ["grandchallenges.ca", "www.grandchallenges.ca"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 141,3 KB; el apex
            # responde 301 al www (Cloudflare, solo cookie __cf_bm). El listado esta
            # partido en dos secciones h2: 'Current Opportunities' (1 tarjeta: Nexa
            # Lighthouse, cierre 2026-12-08) y 'Past Opportunities' (Nexa, cerrada el
            # 2026-08-12), que NUNCA debe emitir candidato. La fecha de cierre sale solo
            # de la frase 'by <mes> <dia>, <ano>'; la pagina no publica apertura.
            # robots.txt legible (200, text/plain, 527 bytes): Disallow del tema
            # WordPress (/wp-admin/, /wp-includes/, /wp-content/{plugins,cache,themes},
            # /feed/, /comments/, */trackback/) y Allow: /wp-content/uploads/.
            # Medición: 1 candidato y 1 con close_date.
            "enabled": True,
        },
        {
            "key": "international-gc-ca",
            "name": "Global Affairs Canada — Funding opportunities for international assistance",
            "base_url": "https://www.international.gc.ca/world-monde/funding-financement/open_calls-appels_ouverts.aspx?lang=eng",
            "country": "Canada",
            "region": "Global",
            "source_type": "html",
            "category": ["grants", "development", "international", "canada"],
            "allowed_domains": ["international.gc.ca", "www.international.gc.ca"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 36,8 KB. La pagina
            # trae DOS tablas: 'Current and upcoming' (5 columnas, con Geographic focus)
            # y 'Closed funding opportunities' (3 columnas, historico 2022-2026) que NUNCA
            # debe emitir candidato; se elige la tabla vigente por la columna Geographic
            # focus, no por orden. Medicion: 3 candidatos y 1 con close_date (Canadian
            # Climate Partnerships, 2026-11-24); las filas con 'N/A' y 'Various' salen con
            # close_date=None + marca close-date-unknown. La fila del Canada Fund for
            # Local Initiatives se descarta a proposito: su enlace es un hub de directorio
            # (cfli-fcil/index.aspx) con plazos por pais, no una ficha con un cierre unico.
            # robots.txt legible (200, text/plain, 1.362 bytes): prohibe /*_draft/,
            # /_admin/, /includes/, /styles/, wbdisable=true y directorios de trabajo; el
            # listado y las fichas .aspx no estan prohibidos.
            "enabled": True,
        },
        {
            "key": "africacdc",
            "name": "Africa CDC — Opportunities (procurement and consultancy calls)",
            "base_url": "https://africacdc.org/opportunity/",
            "country": "African Union",
            "region": "Africa",
            "source_type": "html",
            "category": ["grants", "procurement", "tenders", "health", "africa"],
            "allowed_domains": ["africacdc.org", "www.africacdc.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 141,1 KB, 10
            # `article.post` en la pagina 1 (la paginacion /opportunity/page/2/ es el
            # archivo: mas viejo = cerrado, y NO se recorre). Medicion: 10 candidatos y
            # 1 con close_date (APPM framework agreement, 'SUBMISSION DEADLINE: 9
            # December 2026, 15:00 EAT'); las otras 9 fichas traen el excerpt truncado
            # sin etiqueta de plazo y salen con close_date=None + marca
            # close-date-unknown. Solo cuenta la etiqueta de plazo: las fechas de
            # EMISION ('ISSUED ON: 11 November 2026', 'Date of Issue: 07 August 2026',
            # 'Issued on: 10th July 2026') no son cierre ni apertura, y open_date queda
            # siempre en None. La fecha autoritativa se restaura despues de
            # thin_fill_candidates.
            # robots.txt legible (200, text/plain, 171 bytes, bloque Yoast): Disallow
            # vacio, sin Crawl-delay; el listado y las fichas /opportunity/<slug>/ no
            # estan prohibidos.
            "enabled": True,
        },
        {
            "key": "science-for-africa",
            "name": "Science for Africa Foundation — Tenders and RFPs",
            "base_url": "https://scienceforafrica.foundation/tenders",
            "country": "Kenya",
            "region": "Africa",
            "source_type": "html",
            "category": ["grants", "research", "health", "tenders", "africa"],
            "allowed_domains": [
                "scienceforafrica.foundation",
                "www.scienceforafrica.foundation",
            ],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 52,7 KB. La vista
            # `tenders-block-1-2` de Drupal publica un bloque por convocatoria con el
            # plazo en `<time datetime>` dentro de la linea 'Deadline:'. Medicion: 1
            # candidato y 1 con close_date (RFP for consultancy services for Strategy
            # Development Support, 2026-12-18). El `href` de la ficha trae un espacio
            # final ('/tender/...-foundation ') y se normaliza. La pagina hermana
            # /funding declara 'Currently we have no opportunities available', asi que
            # la fuente de llamados fechados es /tenders. open_date queda siempre en
            # None (la pagina no publica apertura) y la fecha autoritativa se restaura
            # despues de thin_fill_candidates.
            # robots.txt legible (200, text/plain, 2.027 bytes, Drupal por defecto):
            # prohibe /core/, /profiles/, /admin/, /search/, /user/*, /node/add/ y
            # /filter/tips; /tenders y /tender/<slug> no estan prohibidos.
            "enabled": True,
        },
        {
            "key": "royal-society",
            "name": "Royal Society — Grants and Fellowships",
            "base_url": "https://royalsociety.org/grants/search/grant-listings/",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "science", "united kingdom"],
            "allowed_domains": ["royalsociety.org", "www.royalsociety.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): el listado pagina por JS (12 de 30
            # tarjetas y un boton *Load more* sin href; ?page=2 devuelve las mismas 12),
            # asi que el conector usa el endpoint que consume la propia pestana "Open":
            # POST /api/sitecore/GrantListings/PostGrantListings {"tab":"open","page":1}
            # -> 200 text/html 3.827 bytes, 2 `article.card--grant` y "You've viewed 2 of
            # 2". Medicion: 2 candidatos y 2 con close_date (2026-12-03 y 2026-12-01).
            # Las 11 tarjetas `Closed` no se emiten y `Opening 13 January 2027` no es
            # cierre. La fecha autoritativa se restaura despues de thin_fill_candidates.
            # robots.txt legible (200, text/plain, 205 bytes): Allow: / con Disallow de
            # dos rutas de busqueda; sin Crawl-delay.
            # Apagada por medición (2026-11-18): su transporte es un POST al XHR
            # interno del sitio y desde el servidor no se sostiene (el cliente
            # compartido no mantiene la sesión que el sitio espera). Rinde 0 en
            # producción aunque funcione en una prueba aislada.
            "enabled": False,
        },
        {
            "key": "british-academy",
            "name": "British Academy — Funding Schemes",
            "base_url": "https://www.thebritishacademy.ac.uk/funding/",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": [
                "grants",
                "research",
                "humanities",
                "social sciences",
                "united kingdom",
            ],
            "allowed_domains": ["thebritishacademy.ac.uk", "www.thebritishacademy.ac.uk"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 22.675 bytes. La
            # seccion "Open for applications" tiene 7 bloques `div.group` y 6 declaran
            # `p` "Closing date: <fecha>" (2-12-2026 x3, 14-12-2026, 8-1-2027 x2).
            # Medicion: 6 candidatos y 6 con close_date. El septimo bloque ("Additional
            # Needs") es un fondo de apoyo sin plazo y no se emite; open_date queda en
            # None y la fecha autoritativa se restaura despues de thin_fill_candidates.
            # robots.txt legible (200, text/plain, 2.913 bytes, bloque Cloudflare con
            # Content-Signal search=yes): Allow: /, Disallow /admin/ y /search/, y
            # Crawl-delay: 30 -> una sola peticion por corrida.
            # httpx recibe 403 de Cloudflare con cualquier juego de cabeceras (mismo UA y
            # mismas cabeceras dan 200 con curl: es el fingerprint TLS), asi que el fetch
            # usa el render de Playwright (95.742 bytes) y sigue haciendo una peticion.
            "enabled": True,
        },
        {
            "key": "nuffield-foundation",
            "name": "Nuffield Foundation — Funding for Research",
            "base_url": "https://www.nuffieldfoundation.org/funding-for-research",
            "country": "United Kingdom",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "social sciences", "united kingdom"],
            "allowed_domains": ["nuffieldfoundation.org", "www.nuffieldfoundation.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 30.487 bytes, 7
            # `li.fund-card` y 3 abiertas. El listado publica tres plazos y solo uno es
            # fecha completa ("11.59pm 10 December 2026"); "April 2027" no tiene dia y
            # "14 January" no tiene anio, asi que el conector pide como maximo 3 fichas
            # solo para las tarjetas abiertas sin fecha completa (ahi el cronograma
            # publica "Deadline for outline applications: 14 January 2027"). Medicion:
            # 3 candidatos y 2 con close_date; Main Grants queda None + close-date-unknown.
            # robots.txt legible (200, text/plain, 220 bytes): Disallow /wp-admin/, sin
            # Crawl-delay.
            "enabled": True,
        },
        {
            "key": "wt-grant-foundation",
            "name": "William T. Grant Foundation — Funding Opportunities",
            "base_url": "https://wtgrantfoundation.org/funding",
            "country": "United States",
            "region": "North America",
            "source_type": "html",
            "category": ["grants", "research", "youth", "education", "united states"],
            "allowed_domains": ["wtgrantfoundation.org", "www.wtgrantfoundation.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): 200 text/html, 37.279 bytes, 6
            # `div.post-preview` con su tabla `lib-card--funding-table`. Medicion: 2
            # candidatos y 2 con close_date ("Next Deadline: January 6, 2027 3:00 pm
            # EST"); las 4 tarjetas `Status: Closed` no se emiten. La fila "Open date:
            # November 11, 2026" es la apertura: no se toma como cierre ni como
            # apertura, y la fecha autoritativa se restaura despues de
            # thin_fill_candidates.
            # robots.txt legible (200, text/plain, 195 bytes, bloque Yoast): Disallow
            # vacio, sitemap, y Crawl-delay: 10 -> una sola peticion por corrida (la
            # tabla de estado ya viene en el listado). httpx recibe 403 de Cloudflare
            # (mismo UA da 200 con curl: fingerprint TLS), asi que el fetch usa el
            # render de Playwright (160.563 bytes) y sigue siendo una peticion.
            "enabled": True,
        },
        {
            "key": "jacobs-foundation",
            "name": "Jacobs Foundation — Programs and Research Prize",
            "base_url": "https://jacobsfoundation.org/program-landing/",
            "country": "Switzerland",
            "region": "Europe",
            "source_type": "html",
            "category": ["grants", "research", "education", "fellowships", "switzerland"],
            "allowed_domains": ["jacobsfoundation.org", "www.jacobsfoundation.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18). Los listados (/program-landing/,
            # 22 fichas de actividad; /global-projects/) no publican estado ni plazo: el
            # plazo vive en la prosa de la ficha. El conector descubre por la API REST
            # documentada de WordPress
            # (/wp-json/wp/v2/activity?search=Applications close&per_page=20) -> 2 fichas
            # y descarta la que declara `div.programme_status` "Closed". Medicion: 1
            # candidato y 1 con close_date (Klaus J. Jacobs Research Prize, "Applications
            # close 31 January 2027"); open_date queda en None y la fecha autoritativa se
            # restaura despues de thin_fill_candidates.
            # robots.txt legible (200, text/plain, 178 bytes, bloque Yoast): Disallow
            # vacio, sitemap, sin Crawl-delay; la API REST y /activity/<slug>/ no estan
            # prohibidos.
            "enabled": True,
        },
        {
            "key": "climate-kic",
            "name": "Climate-KIC — Open Calls",
            "base_url": "https://www.climate-kic.org/get-involved/open-calls/",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["innovation", "climate", "convocatorias", "european-union"],
            "allowed_domains": ["www.climate-kic.org", "climate-kic.org"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): listado HTML plano (25.140 bytes,
            # una peticion, sin navegador). Selectores medidos: div.bg-white.rounded-20
            # = 118 tarjetas, a[href*="/open-call/"] = 118 enlaces, 118/118 con etiqueta
            # "Deadline" -> 118 convocatorias, 0 nodos de navegacion dentro del selector.
            # Fechas en formato "Deadline YYYY-MM-DD hh:mm: CET": 5 tarjetas con cierre
            # futuro al 2026-11-18 (el resto es archivo 2021-2026 y queda fuera de la
            # ventana de extraccion 2024-2028 -> close_date=None + close-date-unknown).
            # robots.txt legible (200, text/plain, 167 bytes): Allow: / con Disallow de
            # /dlm_uploads/, /twk-tests/ y /custom-rss-feeds/; /get-involved/open-calls/
            # esta permitido.
            "enabled": True,
        },
        {
            "key": "eismea",
            "name": "EISMEA — Calls for Proposals",
            "base_url": "https://eismea.ec.europa.eu/funding-opportunities/calls-proposals_en",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["innovation", "convocatorias", "smes", "european-union"],
            "allowed_domains": ["eismea.ec.europa.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): HTML plano (16.151 bytes). La raiz
            # eismea.ec.europa.eu NO es el listado (redirige a
            # /select-language?destination=/node/1, 2.611 bytes de selector de idioma),
            # por eso el base_url es la pagina de calls. Selectores medidos: article = 5
            # nodos; 4 son article.ecl-content-item con ficha y 1 es el bloque de filtros
            # -> 4 convocatorias, 0 de navegacion (el sitio declara "Calls for proposals
            # (4)", sin paginacion). Fechas: 3 de 4 con "Deadline date" (23/11/2026,
            # 10/12/2026, 05/01/2027); la convocatoria permanente del EIC sale con
            # close_date=None + close-date-unknown. open_date viene de "Opening date".
            # robots.txt legible (200, text/plain, 1.642 bytes, Drupal por defecto):
            # /funding-opportunities/calls-proposals_en permitido.
            "enabled": True,
        },
        {
            "key": "eit-food",
            "name": "EIT Food — Open Calls",
            "base_url": "https://www.eitfood.eu/open-calls-overview",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["innovation", "agrifood", "convocatorias", "european-union"],
            "allowed_domains": ["www.eitfood.eu", "eitfood.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): HTML plano (377.935 bytes, casi todo
            # srcset de imagenes), sin navegador ni API. Selectores medidos:
            # div.relative.flex.w-full.min-h-full.overflow-hidden = 11 tarjetas, todas
            # convocatorias (0 de navegacion) y 9 URLs distintas (dos tarjetas
            # "Highlighted" repiten convocatoria y plazo). Fechas: 11/11 con etiqueta
            # "Deadline: <Month DD, YYYY>" (30/11/2026 ... 27/01/2027); el archivo de
            # /past-open-calls no se parsea. robots.txt legible (200, text/plain, 155
            # bytes): Disallow de /cpresources/, /vendor/, /cache/, /.env y /private/;
            # /open-calls-overview permitido.
            "enabled": True,
        },
        {
            "key": "era-learn",
            "name": "ERA-LEARN — Call Calendar (Joint Calls)",
            "base_url": "https://www.era-learn.eu/network-information/call-calendar",
            "country": "International",
            "region": "Europe",
            "source_type": "html",
            "category": ["research", "innovation", "convocatorias", "european-union"],
            "allowed_domains": ["www.era-learn.eu", "era-learn.eu"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): tabla Plone en HTML plano (94.279
            # bytes). Selectores medidos: table tbody tr = 23 nodos; 3 son la barra de
            # navegacion del calendario (Previous/Today/Next), 1 la cabecera de meses y
            # 21 filas con enlace de ficha -> 21 convocatorias, 0 de navegacion tras
            # filtrar por el enlace (ruido y convocatoria comparten el tr, no el enlace).
            # Fechas: 15 de 21 filas publican "Submission deadline: dd/mm/yyyy" (en las
            # convocatorias de dos etapas se toma la ultima = cierre efectivo); 6 no
            # publican plazo -> close_date=None + close-date-unknown. "Evaluation end
            # date" nunca se usa como cierre. robots.txt legible (200, text/plain, 2.697
            # bytes): User-agent * con Disallow vacio (las restricciones son para
            # Googlebot y bots de IA).
            "enabled": True,
        },
        {
            "key": "turismo-espana",
            "name": "Turismo de España — Convocatorias (Secretaría de Estado de Turismo)",
            "base_url": "https://www.mintur.gob.es/PortalAyudas/Paginas/convocatorias-ayudas.aspx",
            "country": "Spain",
            "region": "Europe",
            "source_type": "html",
            "category": ["convocatorias", "turismo", "spain"],
            "allowed_domains": ["www.mintur.gob.es", "mintur.gob.es"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18). turismo.gob.es NO publica listado de
            # convocatorias: su home en ingles (22.505 bytes) es un portal de enlaces y su
            # pagina de ayudas (ayudas_sector_hotelero.aspx) es prosa sobre Pareer/PIMA SOL
            # con 0 fechas; todos sus enlaces de ayudas apuntan al Portal de Ayudas del
            # propio ministerio (mintur.gob.es), host autoritativo de estas convocatorias
            # (mismo ministerio, no un tercero). Selectores medidos en el listado:
            # div.resultados-ayudas li = 49 nodos, 10 items de convocatoria y 39 de menu
            # de ordenacion/enlaces sociales -> el filtro es h2.titulo, no el li. De los 10
            # items solo 1 declara centro gestor "Secretaria de Estado de Turismo".
            # Fechas: el listado solo publica "Fecha de publicacion"; el cierre vive en la
            # ficha (aside .lista-gestion dl.datos-ayuda -> "Plazo entrega solicitudes" =
            # "Desde 05/08/2026 hasta 30/09/2026") -> 1 de 1 con open_date y close_date
            # (ya vencida: la politica de vigencia no la persiste hoy).
            # robots.txt legible (200, text/plain, 3.984 bytes): User-agent * con
            # Crawl-delay: 30 y Disallow de /Lists/, /SiteAssets/, /_Layouts/ y 4 paginas
            # de empleo; /PortalAyudas/ permitido, pero el Crawl-delay acota las fichas por
            # corrida (MAX_DETAIL_FETCHES=5).
            "enabled": True,
        },
        {
            "key": "proinnovate-startup",
            "name": "ProInnóvate — StartUp Perú (Concursos)",
            "base_url": "https://startup.proinnovate.gob.pe/concursos/",
            "country": "Peru",
            "region": "Latin America",
            "source_type": "html",
            "category": ["innovation", "entrepreneurship", "startups", "convocatorias", "peru"],
            "allowed_domains": ["startup.proinnovate.gob.pe"],
            "scraping_frequency": "daily",
            # Fetch verificado en vivo (2026-11-18): WordPress/WPBakery en HTML plano
            # (132.863 bytes), sin navegador ni API. Selectores medidos:
            # div.vc_column-inner con a.nectar-button[href] = 13 nodos -> 11 concursos
            # distintos (2 tarjetas repetidas por el maquetador), 0 de navegacion.
            # Fechas: el listado NO publica plazo (0/11) y la ficha tampoco: publica estado
            # en texto y las 11 tarjetas declaran CERRADO (las fichas dicen "Convocatoria
            # Cerrada"). El conector descarta lo que el sitio declara cerrado y emite el
            # resto con close_date=None + close-date-unknown. Medicion de hoy: 0
            # candidatos porque no hay ningun concurso abierto; queda listo para la
            # proxima convocatoria. robots.txt legible (200, text/plain, 127 bytes):
            # Disallow solo de /wp-admin/.
            "enabled": True,
        },
    ]

    inserted = 0
    updated = 0
    skipped = 0

    # Assign tier based on source key and source_type
    def _assign_tier(defn: dict) -> str:
        key = defn.get("key", "")
        source_type = defn.get("source_type", "html")
        # Strategic: proven high-quality connectors
        strategic = {
            "grants-gov",
            "grants-gov-rss",
            "grants-gov-forecast",
            "simpler-grants",
            "nsf-funding",
            "nsf-funding-rss",
            "minciencias",
            "icetex-vigentes",
            "icetex-otras-becas",
            "innpulsa",
            "apc-colombia",
            "ukri-opportunities",
            "wellcome-grants",
            "horizon-europe-sedia",
            "anii-uruguay",
            "novo-nordisk-grants",
            "global-innovation-fund",
            "undef",
            "unesco-call-for-proposals",
            "unwomen-innovate",
            "usaid-grants",
            "eic-accelerator",
            "giz-funding",
            "procolombia-convocatorias",
            "findeter-convocatorias",
            "fondecyt-chile",
            "conicet-argentina",
            "fapesp-brasil",
            "cnpq-brasil",
            "developmentaid-tenders",
            "world-bank-procurement",
            "usa-gov-challenges",
            "fogarty-funding-opps",
        }
        # Complementary: useful but lower data quality
        complementary = {
            "lundbeck-foundation",
            "velux-foundation",
            "idrc-funding",
            "cdti-convocatorias",
            "isciii-convocatorias",
            "mincit-innovacion",
            "mineducacion-becas",
            "uniandes-investigacion",
            "colfuturo-convocatorias",
            "gates-foundation-grants",
            "dfg-grants",
            "colciencias-historico",
            "universidad-nacional-colombia",
            "universidad-antioquia",
            "camara-comercio-bogota",
            "camara-comercio-medellin",
            "camara-comercio-cali",
            "concytec-peru",
            "conacyt-paraguay",
            "bid-convocatorias",
            "oei-convocatorias",
            "cepal-convocatorias",
            "camara-comercio-bquilla",
            "fapemig-brasil",
            "anp-brasil",
            "undp-funding",
            "ford-foundation-grants",
            "rockefeller-foundation",
            "mozilla-foundation",
            "interamerican-foundation",
            "global-environment-facility",
            "green-climate-fund",
            "sida-sweden",
            "norad-norway",
            "danida-denmark",
            "darwin-initiative",
            "eureka-network-biotech",
            "embo-fellowships",
            "msca-funding",
            "open-society-grants",
            "who-tdr-grants",
            "adaptation-fund-apply",
            "unicef-venture-fund",
            "volkswagenstiftung-funding",
            "sdde-bogota-convocatorias",
            "eafit-becas-financiacion",
            "hubbog-aceleracion",
            "urosario-fondos-concursables",
            "hhmi-programs",
            "idartes-convocatorias",
            "medellin-desarrollo-economico",
            "camara-bucaramanga-programas",
            "fundacion-bolivar-davivienda",
            "tecnova-convocatorias",
            "creame-oportunidades",
            "uniandes-oportunidades-investigacion",
            "fontur-programas",
            "idartes-pde-portafolio-2026",
            "fondo-mujer-beneficiarias",
            "fondo-mujer-proveedores",
            "bogota-desarrollo-economico",
            "bogota-oportunidades",
            "cundinamarca-convocatorias",
            "isa-innovacion",
            "idrd-convocatorias",
            "secihti-mexico-ciencias",
            "secihti-mexico-becas-extranjero",
            "segib-noticias",
            "oas-scholarships",
            "fundacion-carolina-becas",
            "clacso-concursos",
            "agencia-id-argentina",
            "senacyt-panama",
            "commonwealth-scholarships",
            "unitar-courses",
            "educationusa-scholarships",
            "iie-programs",
            "macarthur-programs",
            "mext-scholarships",
            "worldbank-scholarships",
            "amazon-research-awards",
            "nuffic-scholarships",
            "nz-manaaki-scholarships",
            "owsd-fellowships",
            "ashoka-fellowship",
            "erc-grants",
            "simons-funding",
            "sloan-grants",
            "climateworks-programs",
            "rhodes-scholarship",
            "knight-hennessy-scholars",
            "gates-cambridge",
            "acumen-fellowship",
            "vliruos-scholarships",
            "twas-opportunities",
            "schmidt-sciences",
            "echoing-green-fellowship",
            "mincultura-sinac-dashboard",
            "mincultura-sinac-portafolios",
            "mincultura-sinac-avisos",
            "idt-experiencias-2026",
            "idt-noticias",
            "finagro-lec-2026",
            "finagro-beneficiarios",
            "bogota-cultura-recreacion",
            "moore-grant-opportunities",
            "mitacs-programs",
            "templeton-funding-areas",
            "mellon-grant-programs",
            "humboldt-sponsorship-programmes",
            "boell-scholarships",
            "fes-studienfoerderung",
            "pronabec-becas",
            "bancoldex-convocatorias",
            "sena-convocatorias",
            "artesanias-colombia",
            "colombia-productiva",
            "mintic-convocatorias",
            "minambiente-colombia",
            "icbf-convocatorias",
            "supersolidaria-convocatorias",
            "fondo-emprender-sena",
            "connect-bogota",
            "innpulsa-colombia-startup",
            "procolombia-inversion",
            "fapesp-pipe",
            "capes-brasil",
            "inct-brasil",
        }
        if key in strategic:
            return "strategic"
        if key in complementary:
            return "complementary"
        return "experimental"

    for definition in source_definitions:
        source = db.scalar(select(Source).where(Source.key == definition["key"]))
        if source:
            owned_by_other = (
                source.organization_id is not None
                and source.organization_id != organization.id
            )
            if owned_by_other:
                skipped += 1
                continue
            # Claim unowned sources, or refresh sources we already own when
            # the admin passes ?force=true.
            if force or source.organization_id is None:
                source.organization_id = organization.id
                source.name = definition["name"]
                source.base_url = definition["base_url"]
                source.country = definition["country"]
                source.region = definition["region"]
                source.source_type = definition["source_type"]
                source.category = definition["category"]
                source.scraping_frequency = definition.get("scraping_frequency", "daily")
                source.allowed_domains = definition["allowed_domains"]
                source.connector_config = definition.get("connector_config")
                source.enabled = definition.get("enabled", True)
                source.tier = _assign_tier(definition)
                updated += 1
            else:
                skipped += 1
            continue
        db.add(
            Source(
                organization_id=None if bootstrap_mode else organization.id,
                name=definition["name"],
                key=definition["key"],
                base_url=definition["base_url"],
                country=definition["country"],
                region=definition["region"],
                source_type=definition["source_type"],
                category=definition["category"],
                scraping_frequency=definition.get("scraping_frequency", "daily"),
                allowed_domains=definition["allowed_domains"],
                connector_config=definition.get("connector_config"),
                enabled=definition.get("enabled", True),
                tier=_assign_tier(definition),
            )
        )
        inserted += 1
    return {
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "total": len(source_definitions),
    }


def seed() -> None:
    create_all()
    db = SessionLocal()
    try:
        organization = db.scalar(
            select(Organization).where(Organization.slug == "convocaradar-local")
        )
        if not organization:
            organization = Organization(
                name="ConvocaRadar Local",
                slug="convocaradar-local",
                type="university",
                country="Colombia",
                website="https://convocaradar.local",
            )
            db.add(organization)
            db.flush()
            db.add(
                OrganizationProfile(
                    organization_id=organization.id,
                    description="Perfil local para vigilancia de innovacion, investigacion y emprendimiento.",
                    country="Colombia",
                    regions_of_interest=["LatAm", "Global"],
                    organization_type="university",
                    areas_of_interest=[
                        "innovacion",
                        "investigacion",
                        "inteligencia artificial",
                        "sostenibilidad",
                    ],
                    funding_types=["grant", "cofinancing", "award"],
                    min_funding_amount=10000000,
                    max_funding_amount=500000000,
                    preferred_currencies=["COP", "USD", "EUR"],
                    eligible_international=True,
                    languages=["es", "en"],
                    has_research_groups=True,
                    has_company_partners=True,
                    has_university_partners=True,
                    application_capacity="high",
                )
            )

        # Create all 202 sources WITHOUT an organization_id (unowned).
        # This allows ANY org to claim them when they register, via the
        # query (organization_id IS NULL) in the sources endpoint and
        # the seed_default_sources claim logic in enqueue_seed_default_sources.
        seed_default_sources(db, organization, bootstrap_mode=True)

        _seed_admin_user(db, organization)
        _seed_faculties_if_needed(db, organization)

        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    seed()
