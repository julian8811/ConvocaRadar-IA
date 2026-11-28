from app.connectors.configurable_html import ConfigurableHtmlConnector
from app.connectors.cultured_api import CulturedConvocatoriasConnector  # noqa: F401 — @register side effect
from app.connectors.registry import get_connector
from app.connectors import common
from app.connectors.generic_html import GenericHtmlConnector

from app.connectors.grants_gov import (  # noqa: F401 — @register side effect
    GrantsGovConnector,
    GrantsGovForecastConnector,
)
from app.connectors.grants_gov_rss import GrantsGovRssConnector
from app.connectors.apc_colombia import ApcColombiaConnector  # noqa: F401 — @register side effect
from app.connectors.api import ApiConnector
from app.connectors.icetex import IcetexConnector  # noqa: F401 — @register side effect
from app.connectors.innovamos import InnovamosConnector  # noqa: F401 — @register side effect
from app.connectors.hybrid import HybridConnector
from app.connectors.nsf import NSFFundingConnector, NSFFundingRssConnector  # noqa: F401 — @register side effect
from app.connectors.manual import ManualConnector
from app.connectors.innpulsa import InnpulsaConnector  # noqa: F401 — @register side effect
from app.connectors.minciencias import MincienciasConnector  # noqa: F401 — @register side effect
from app.connectors.mineducacion import MineducacionConnector  # noqa: F401 — @register side effect
from app.connectors.unesco import UNESCOConnector  # noqa: F401 — @register side effect
from app.connectors.pdf import PdfConnector
from app.connectors.rss import RssConnector
from app.connectors.simpler_grants import SimplerGrantsConnector  # noqa: F401 — @register side effect
from app.connectors.undef import UNDEFConnector  # noqa: F401 — @register side effect
from app.connectors.ukri import UKRIConnector  # noqa: F401 — @register side effect
from app.connectors.unwomen_innovate import UnwomenInnovateConnector  # noqa: F401 — @register side effect
from app.connectors.wordpress_grants import WordPressGrantsConnector
from app.connectors.mincit import MincitConvocatoriasConnector  # noqa: F401 — @register side effect
from app.connectors.wellcome import WellcomeConnector  # noqa: F401 — @register side effect
from app.connectors.bdn_convocatorias import BdnConvocatoriasConnector
from app.connectors.heading_list_html import HeadingListHtmlConnector
from app.connectors.idrc_funding import IdrcFundingConnector  # noqa: F401 — @register side effect
from app.connectors.usaid_grants import UsaidGrantsConnector  # noqa: F401 — @register side effect
from app.connectors.giz_funding import GizFundingConnector

# from app.connectors.cordis_h2020 import CordisH2020Connector  # Removed: Horizon 2020 ended in 2020
from app.connectors.eic_accelerator import EicAcceleratorConnector  # noqa: F401 — @register side effect
from app.connectors.global_innovation_fund import GlobalInnovationFundConnector  # noqa: F401 — @register side effect
from app.connectors.procolombia_convocatorias import ProcolombiaConvocatoriasConnector  # noqa: F401 — @register side effect
from app.connectors.anii_uruguay import AniiUruguayConnector  # noqa: F401 — @register side effect
from app.connectors.development_aid import DevelopmentAidConnector
from app.connectors.dane import DaneConnector
from app.connectors.brazil_portals import FapemigConnector, FinepConnector
from app.connectors.findeter import FindeterConnector  # noqa: F401 — @register side effect
from app.connectors.uniandes import UniandesConnector  # noqa: F401 — @register side effect
from app.connectors.cost_open_calls import CostOpenCallsConnector  # noqa: F401
from app.connectors.ft_search_v2 import (  # noqa: F401 — @register side effect; overrides erc/horizon/msca/creative
    CreativeEuropeV2Connector,
    ErcV2Connector,
    HorizonV2Connector,
    MscaV2Connector,
)
from app.connectors.caricom import CaricomConnector  # noqa: F401
from app.connectors.ascun import AscunConnector  # noqa: F401
from app.connectors.caf import CafConvocatoriasConnector  # noqa: F401 — @register side effect
from app.connectors.ungm import UngmNoticesConnector  # noqa: F401 — @register side effect
from app.connectors.ted import TedSearchConnector  # noqa: F401 — @register side effect
from app.connectors.eit import EitOpportunitiesConnector  # noqa: F401 — @register side effect
from app.connectors.een import EenPartneringConnector  # noqa: F401 — @register side effect
from app.connectors.eu_tourism import (  # noqa: F401 — @register side effect
    EuTourismFundingConnector,
)
from app.connectors.adb import (  # noqa: F401 — @register side effect
    AdbBusinessOpportunitiesConnector,
)
from app.connectors.afdb import (  # noqa: F401 — @register side effect
    AfdbCurrentSolicitationsConnector,
)
from app.connectors.grantconnect import (  # noqa: F401 — @register side effect
    GrantConnectAuConnector,
)
from app.connectors.canada import (  # noqa: F401 — @register side effect
    CanadaResearchCalendarConnector,
)
from app.connectors.icetex_snibce import (  # noqa: F401 — @register side effect
    IcetexSnibceConnector,
)
from app.connectors.untourism import (  # noqa: F401 — @register side effect
    UntourismStartupsConnector,
)
from app.connectors.terra_viva import (  # noqa: F401 — @register side effect
    TerraVivaGrantsConnector,
)
from app.connectors.opportunity_desk import (  # noqa: F401 — @register side effect
    OpportunityDeskConnector,
)
from app.connectors.fundsforngos import (  # noqa: F401 — @register side effect
    FundsForNgosConnector,
)
from app.connectors.funding_radar import (  # noqa: F401 — @register side effect
    FundingRadarConnector,
)
from app.connectors.grantbite import (  # noqa: F401 — @register side effect
    GrantbiteConnector,
)
from app.connectors.vc4a import (  # noqa: F401 — @register side effect
    Vc4aProgramsConnector,
)
from app.connectors.inpart import (  # noqa: F401 — @register side effect
    InpartCampaignsConnector,
)
from app.connectors.halo import (  # noqa: F401 — @register side effect
    HaloScienceConnector,
)
from app.connectors.wazoku import (  # noqa: F401 — @register side effect
    WazokuInnocentiveConnector,
)
from app.connectors.herox import (  # noqa: F401 — @register side effect
    HeroxConnector,
)
from app.connectors.mit_solve import (  # noqa: F401 — @register side effect
    MitSolveConnector,
)
from app.connectors.devpost import (  # noqa: F401 — @register side effect
    DevpostConnector,
)
from app.connectors.yet2 import (  # noqa: F401 — @register side effect
    Yet2Connector,
)
from app.connectors.anr import (  # noqa: F401 — @register side effect
    AnrFranceConnector,
)
from app.connectors.arc import (  # noqa: F401 — @register side effect
    ArcAustraliaConnector,
)
from app.connectors.cihr import (  # noqa: F401 — @register side effect
    CihrCanadaConnector,
)
from app.connectors.nwo import (  # noqa: F401 — @register side effect
    NwoNetherlandsConnector,
)
from app.connectors.fct import (  # noqa: F401 — @register side effect
    FctPortugalConnector,
)
from app.connectors.aka import (  # noqa: F401 — @register side effect
    AkaFinlandConnector,
)
from app.connectors.tubitak import (  # noqa: F401 — @register side effect
    TubitakTurkeyConnector,
)
from app.connectors.snf import (  # noqa: F401 — @register side effect
    SnfSwitzerlandConnector,
)
from app.connectors.ncn import (  # noqa: F401 — @register side effect
    NcnPolandConnector,
)
from app.connectors.fnr import (  # noqa: F401 — @register side effect
    FnrLuxembourgConnector,
)
from app.connectors.forskningsradet import (  # noqa: F401 — @register side effect
    ForskningsradetNorwayConnector,
)
from app.connectors.frs_fnrs import (  # noqa: F401 — @register side effect
    FrsFnrsBelgiumConnector,
)
from app.connectors.research_ireland import (  # noqa: F401 — @register side effect
    ResearchIrelandConnector,
)
from app.connectors.nrf_kenya import (  # noqa: F401 — @register side effect
    NrfKenyaConnector,
)
from app.connectors.sshrc import (  # noqa: F401 — @register side effect
    SshrcCanadaConnector,
)
from app.connectors.aei_spain import (  # noqa: F401 — @register side effect
    AeiSpainConnector,
)
from app.connectors.samrc import (  # noqa: F401 — @register side effect
    SamrcConnector,
)
from app.connectors.vr_sweden import (  # noqa: F401 — @register side effect
    VrSwedenConnector,
)
from app.connectors.icmr import (  # noqa: F401 — @register side effect
    IcmrIndiaConnector,
)
from app.connectors.nrf_korea import (  # noqa: F401 — @register side effect
    NrfKoreaConnector,
)
from app.connectors.ies_ed import (  # noqa: F401 — @register side effect
    IesEdConnector,
)
from app.connectors.neh import (  # noqa: F401 — @register side effect
    NehGrantsConnector,
)
from app.connectors.icgeb import (  # noqa: F401 — @register side effect
    IcgebConnector,
)
from app.connectors.world_bank import WorldBankConnector  # noqa: F401 — @register side effect
from app.connectors.gavi import GaviCsoFundingConnector  # noqa: F401 — @register side effect
from app.connectors.elrha import ElrhaFundingConnector  # noqa: F401 — @register side effect
from app.connectors.trustafrica import TrustAfricaCallsConnector  # noqa: F401 — @register side effect
from app.connectors.fondation_de_france import (  # noqa: F401 — @register side effect
    FondationDeFranceConnector,
)
from app.connectors.grand_challenges_canada import (  # noqa: F401 — @register side effect
    GrandChallengesCanadaConnector,
)
from app.connectors.international_gc import (  # noqa: F401 — @register side effect
    InternationalGcFundingConnector,
)
from app.connectors.africacdc import (  # noqa: F401 — @register side effect
    AfricaCdcOpportunitiesConnector,
)
from app.connectors.science_for_africa import (  # noqa: F401 — @register side effect
    ScienceForAfricaTendersConnector,
)
from app.connectors.royal_society import (  # noqa: F401 — @register side effect
    RoyalSocietyConnector,
)
from app.connectors.british_academy import (  # noqa: F401 — @register side effect
    BritishAcademyFundingConnector,
)
from app.connectors.nuffield import (  # noqa: F401 — @register side effect
    NuffieldFoundationConnector,
)
from app.connectors.wt_grant import (  # noqa: F401 — @register side effect
    WtGrantFoundationConnector,
)
from app.connectors.jacobs_foundation import (  # noqa: F401 — @register side effect
    JacobsFoundationConnector,
)
from app.connectors.climate_kic import (  # noqa: F401 — @register side effect
    ClimateKicConnector,
)
from app.connectors.eismea import (  # noqa: F401 — @register side effect
    EismeaCallsConnector,
)
from app.connectors.eit_food import (  # noqa: F401 — @register side effect
    EitFoodOpenCallsConnector,
)
from app.connectors.era_learn import (  # noqa: F401 — @register side effect
    EraLearnCallCalendarConnector,
)
from app.connectors.turismo_espana import (  # noqa: F401 — @register side effect
    TurismoEspanaConnector,
)
from app.connectors.proinnovate_startup import (  # noqa: F401 — @register side effect
    ProinnovateStartupConnector,
)


# Listings that publish the deadline as a labelled field of the card, outside
# the title link (auditoría de fechas 2026-11-18, clase A). The generic
# connector walks to the card only for the keys listed here.
CARD_DATE_LABEL_SOURCES: dict[str, tuple[str, ...]] = {
    "inct-brasil": common.DEFAULT_CLOSE_DATE_LABELS,
}

# Declarative listings whose card states the deadline with a phrase the seed
# config does not know yet (auditoría de fechas, ronda 2 2026-11-18, clase A).
# Simons renders it as its own card field
# (`<p class="grant-tease__deadline">Apply by December 1, 2026</p>`) and the
# card walk in ConfigurableHtmlConnector only reads *declared* labels, so the
# phrase has to be declared. Scoped per source on purpose: adding it to the
# shared default labels would widen the walk for ~120 sources.
EXTRA_CARD_DATE_LABELS: dict[str, tuple[str, ...]] = {
    "simons-funding": ("Apply by",),
}


def _with_extra_date_labels(source_key: str, connector_config: dict) -> dict:
    """Merge the source's extra card date labels into its declarative config."""
    extra: tuple[str, ...] = EXTRA_CARD_DATE_LABELS.get(source_key, ())
    if not extra:
        return connector_config
    labels = list(connector_config.get("date_labels") or [])
    for label in extra:
        if label not in labels:
            labels.append(label)
    return {**connector_config, "date_labels": labels}


WORDPRESS_GRANT_SOURCE_KEYS = {
    "novo-nordisk-grants",
}

BDN_CONVOCATORIAS_SOURCE_KEYS = {
    "cdti-convocatorias": {
        "search_query": "CDTI",
        "entity_name": "CDTI",
        "default_country": "Spain",
        "allowed_domains": [
            "infosubvenciones.es",
            "www.infosubvenciones.es",
            "cdti.es",
            "www.cdti.es",
        ],
    },
    "isciii-convocatorias": {
        "search_query": "Instituto de Salud Carlos III",
        "entity_name": "ISCIII",
        "default_country": "Spain",
        "allowed_domains": [
            "infosubvenciones.es",
            "www.infosubvenciones.es",
            "isciii.es",
            "www.isciii.es",
        ],
    },
}

HEADING_LIST_SOURCE_KEYS = {
    "lundbeck-foundation": {
        "entity_name": "Lundbeck Foundation",
        "default_country": "Denmark",
        "allowed_domains": ["lundbeckfonden.com"],
    },
    "velux-foundation": {
        "entity_name": "Velux Fonden",
        "default_country": "Denmark",
        "allowed_domains": ["veluxfonden.dk"],
    },
}


def _bdn_connector(source_key: str, base_url: str) -> BdnConvocatoriasConnector:
    config = BDN_CONVOCATORIAS_SOURCE_KEYS[source_key]
    return BdnConvocatoriasConnector(
        source_key,
        base_url,
        search_query=config["search_query"],
        entity_name=config["entity_name"],
        default_country=config.get("default_country", "Spain"),
        allowed_domains=config.get("allowed_domains"),
    )


def _heading_list_connector(source_key: str, base_url: str) -> HeadingListHtmlConnector:
    config = HEADING_LIST_SOURCE_KEYS[source_key]
    return HeadingListHtmlConnector(
        source_key,
        base_url,
        entity_name=config["entity_name"],
        default_country=config["default_country"],
        allowed_domains=config["allowed_domains"],
    )


def _wordpress_connector(source_key: str, base_url: str) -> WordPressGrantsConnector:
    defaults = {
        "novo-nordisk-grants": {
            "entity_name": "Novo Nordisk Foundation",
            "default_country": "Denmark",
            "allowed_domains": ["novonordiskfonden.dk"],
            # Catalog ~136 grants / 2 pages; 3 pages (300 items) cover it with
            # margin while keeping worst-case fetch ~= 45s (was ~150s).
            "max_pages": 3,
            # T4: the WP list always carries ``acf: []`` (no funding/dates);
            # the detail fichas do. Opt-in per source, novo only.
            "detail_enrichment": True,
        },
        "ascun-convocatorias": {
            "entity_name": "ASCUN Colombia",
            "default_country": "Colombia",
            "allowed_domains": ["ascun.org.co", "www.ascun.org.co"],
            # WP paginates ~9 pages x100 posts; 3 pages (newest 300) bound
            # fetch (~45s worst) while parse caps at 200 and persist
            # timeboxes the rest — same precedent as novo.
            "max_pages": 3,
            # Legacy behaviour: ascun posts already carry the fields the list
            # needs, so it never fetches a detail page.
            "detail_enrichment": False,
        },
    }
    config = defaults.get(source_key, {})
    return WordPressGrantsConnector(
        source_key,
        base_url,
        entity_name=config.get("entity_name"),
        default_country=config.get("default_country", "Por validar"),
        allowed_domains=config.get("allowed_domains"),
        max_pages=config.get("max_pages"),
        detail_enrichment=bool(config.get("detail_enrichment", False)),
    )


def connector_for(
    source_key: str,
    base_url: str | None = None,
    source_type: str | None = None,
    *,
    entity_name: str | None = None,
    default_country: str | None = None,
    default_categories: list[str] | None = None,
    connector_config: dict | None = None,
):
    # â”€â”€ Special construction cases (non-standard __init__) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    # These connectors take ``source_key`` as a positional argument, so
    # the standard ``cls(base_url, **kwargs)`` registry pattern doesn't
    # fit.  They *are* registered for introspection but must be constructed
    # explicitly here during the gradual migration.
    if source_key in {"innovamos-fid", "innovamos-global-innovation-fund"}:
        return InnovamosConnector(source_key, base_url or "")
    if source_key == "innpulsa-colombia-startup":
        # Same API surface as ``innpulsa``; distinct source_key for catalog identity.
        connector = InnpulsaConnector(base_url or "")
        connector.source_key = source_key
        return connector
    if source_key == "finep-brasil":
        return FinepConnector(
            source_key,
            base_url or "",
            entity_name=entity_name or "FINEP",
            default_country=default_country or "Brazil",
            default_categories=default_categories,
        )
    if source_key == "fapemig-brasil":
        return FapemigConnector(
            source_key,
            base_url or "",
            entity_name=entity_name or "FAPEMIG",
            default_country=default_country or "Brazil",
            default_categories=default_categories,
        )
    if source_key in CARD_DATE_LABEL_SOURCES and source_type in (None, "html"):
        return GenericHtmlConnector(
            source_key,
            base_url or "",
            entity_name=entity_name,
            default_country=default_country,
            default_categories=default_categories,
            card_date_labels=CARD_DATE_LABEL_SOURCES[source_key],
        )
    if source_key == "dane-convocatorias":
        return DaneConnector(
            source_key,
            base_url or "",
            entity_name=entity_name or "DANE",
            default_country=default_country or "Colombia",
            default_categories=default_categories,
        )
    if source_key == "developmentaid-tenders":
        return DevelopmentAidConnector(
            source_key, base_url or "", connector_config=connector_config
        )
    if source_key == "ted-search":
        # El Search API de TED acepta query/ventana por connector_config
        # (``window_days``) y una clave opcional (``api_key``), así que necesita
        # construcción explícita: el registry sólo pasa ``base_url``.
        return TedSearchConnector(base_url or "", connector_config=connector_config)
    if source_key == "grants-gov-rss":
        return GrantsGovRssConnector(source_key, base_url or "")
    if source_key == "nsf-funding-rss":
        return NSFFundingRssConnector(source_key, base_url or "")
    if source_key in BDN_CONVOCATORIAS_SOURCE_KEYS:
        return _bdn_connector(source_key, base_url or "")
    if source_key in {"lundbeck-foundation", "velux-foundation"}:
        return _heading_list_connector(source_key, base_url or "")
    if source_key == "giz-funding":
        return GizFundingConnector(base_url)
    if source_key in WORDPRESS_GRANT_SOURCE_KEYS or "/wp-json/wp/v2/" in (base_url or ""):
        return _wordpress_connector(source_key, base_url or "")

    # â”€â”€ Connector registry (gradual migration) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    # Registered connectors with standard ``__init__(self, base_url)`` are
    # handled here.  Unregistered keys raise ``KeyError`` and fall through
    # to the traditional if-elif chain below.
    try:
        if connector_config:
            # El connector_config del seed tiene que llegar al conector: ahí
            # viven el motor de fetch por fuente (``fetch_engine``,
            # ``curl_impersonate``) y cualquier otra clave declarativa que el
            # conector lea. Antes se descartaba en silencio en esta rama.
            # ``get_connector`` filtra las claves que el constructor no acepta,
            # así que los conectores sin ``**kwargs`` no se rompen.
            return get_connector(source_key, base_url, connector_config=connector_config)
        return get_connector(source_key, base_url)
    except KeyError:
        pass

    # â”€â”€ Traditional if-elif chain (connectors that use non-standard
    #    __init__ or special construction. Standard connectors are
    #    resolved via @register() in the registry above). â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    if source_type == "manual":
        return ManualConnector(source_key, base_url or "")
    if source_type == "pdf":
        return PdfConnector(source_key, base_url or "")
    if source_type == "hybrid":
        return HybridConnector(source_key, base_url or "")
    if source_type == "api":
        return ApiConnector(source_key, base_url or "")
    if source_type == "rss":
        return RssConnector(source_key, base_url or "")
    if source_key.endswith("-rss") or (base_url or "").lower().endswith((".xml", ".rss")):
        return RssConnector(source_key, base_url or "")
    # SDD Change A: if a declarative connector_config is provided, use
    # ConfigurableHtmlConnector instead of hardcoded GenericHtmlConnector.
    if connector_config is not None:
        return ConfigurableHtmlConnector(
            source_key,
            base_url or "",
            _with_extra_date_labels(source_key, connector_config),
            entity_name=entity_name,
            default_country=default_country,
            default_categories=default_categories,
        )
    return GenericHtmlConnector(
        source_key,
        base_url or "",
        entity_name=entity_name,
        default_country=default_country,
        default_categories=default_categories,
    )
