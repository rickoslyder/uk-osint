"""Canonical registry of all 17 UK OSINT data sources and pure dispatch/verdict tables (zero I/O).

This module is the single source of truth for:
- Source identifiers (``SourceId``) and bitflags (``DataSources``)
- Query-shape classification and per-source eligibility dispatch rules
- Overall search verdict classification (``complete | partial | failed | empty``)
- Web query params, response buckets, and UI tab mappings

The finite decision tables in this module are exported directly to Lean 4
(``formal/lean/OsintProofs/GeneratedTables.lean``) for machine-checked proofs.
"""

from dataclasses import dataclass
from enum import Enum, Flag, auto
from typing import Optional

from .parsing import is_uk_company_number, is_uk_postcode, is_uk_vehicle_registration
from .resilience import CircuitState, ErrorCode


class DataSources(Flag):
    """Flags for selecting which data sources to search."""

    NONE = 0
    COMPANIES_HOUSE = auto()
    MOT_HISTORY = auto()
    BAILII = auto()
    CONTRACTS_FINDER = auto()
    CHARITY_COMMISSION = auto()
    FCA_REGISTER = auto()
    DVLA_VEHICLE = auto()
    ELECTORAL_COMMISSION = auto()
    POLICE_DATA = auto()

    # Extended data sources
    INSOLVENCY_SERVICE = auto()
    DISQUALIFIED_DIRECTORS = auto()
    PSC_REGISTER = auto()
    LAND_REGISTRY = auto()
    UK_SANCTIONS = auto()
    FOOD_STANDARDS = auto()
    GAZETTE = auto()
    CQC = auto()

    # Convenience combinations - original
    ALL_ORIGINAL = (
        COMPANIES_HOUSE
        | MOT_HISTORY
        | BAILII
        | CONTRACTS_FINDER
        | CHARITY_COMMISSION
        | FCA_REGISTER
        | DVLA_VEHICLE
        | ELECTORAL_COMMISSION
    )
    ALL_WITH_POLICE = ALL_ORIGINAL | POLICE_DATA

    # Convenience combinations - with extended sources
    ALL = (
        COMPANIES_HOUSE
        | MOT_HISTORY
        | BAILII
        | CONTRACTS_FINDER
        | CHARITY_COMMISSION
        | FCA_REGISTER
        | DVLA_VEHICLE
        | ELECTORAL_COMMISSION
        | INSOLVENCY_SERVICE
        | LAND_REGISTRY
        | UK_SANCTIONS
        | FOOD_STANDARDS
        | GAZETTE
        | CQC
    )

    ALL_EXTENDED = ALL | POLICE_DATA | DISQUALIFIED_DIRECTORS | PSC_REGISTER

    # Domain-specific combinations
    BUSINESS = COMPANIES_HOUSE | CONTRACTS_FINDER | CHARITY_COMMISSION | FCA_REGISTER
    BUSINESS_EXTENDED = BUSINESS | DISQUALIFIED_DIRECTORS | PSC_REGISTER | GAZETTE
    FINANCIAL = FCA_REGISTER | COMPANIES_HOUSE | UK_SANCTIONS
    LEGAL = BAILII | GAZETTE | INSOLVENCY_SERVICE
    VEHICLES = MOT_HISTORY | DVLA_VEHICLE
    POLITICAL = ELECTORAL_COMMISSION
    PROPERTY = LAND_REGISTRY
    HEALTHCARE = CQC | FOOD_STANDARDS
    REGULATORY = UK_SANCTIONS | INSOLVENCY_SERVICE | DISQUALIFIED_DIRECTORS

    # Person-focused searches
    PERSON_DUE_DILIGENCE = (
        COMPANIES_HOUSE
        | INSOLVENCY_SERVICE
        | DISQUALIFIED_DIRECTORS
        | UK_SANCTIONS
        | GAZETTE
        | BAILII
    )


class SourceId(str, Enum):
    """Canonical identifiers for all 17 UK government data sources."""

    COMPANIES_HOUSE = "companies_house"
    MOT_HISTORY = "mot_history"
    BAILII = "bailii"
    CONTRACTS_FINDER = "contracts_finder"
    CHARITY_COMMISSION = "charity_commission"
    FCA_REGISTER = "fca_register"
    DVLA_VEHICLE = "dvla_vehicle"
    ELECTORAL_COMMISSION = "electoral_commission"
    POLICE_DATA = "police_data"
    INSOLVENCY_SERVICE = "insolvency_service"
    DISQUALIFIED_DIRECTORS = "disqualified_directors"
    PSC_REGISTER = "psc_register"
    LAND_REGISTRY = "land_registry"
    UK_SANCTIONS = "uk_sanctions"
    FOOD_STANDARDS = "food_standards"
    GAZETTE = "gazette"
    CQC = "cqc"


class QueryKind(str, Enum):
    """Classified shape of a search query."""

    POSTCODE = "postcode"
    VEHICLE_REG = "vehicle_reg"
    COMPANY_NUMBER = "company_number"
    GENERAL = "general"


class QueryRequirement(str, Enum):
    """Query shape required by a source before issuing upstream calls."""

    ANY = "any"
    POSTCODE_ONLY = "postcode_only"
    VEHICLE_REG_ONLY = "vehicle_reg_only"
    COMPANY_NUMBER_ONLY = "company_number_only"


class AuthRequirement(str, Enum):
    """API key requirement level for a source."""

    NONE = "none"
    OPTIONAL = "optional"
    REQUIRED = "required"


class DispatchDecision(str, Enum):
    """Pure decision for whether to execute or skip an enabled source."""

    RUN = "run"
    SKIP_QUERY_MISMATCH = "skip_query_mismatch"
    SKIP_UNCONFIGURED = "skip_unconfigured"
    SKIP_CIRCUIT_OPEN = "skip_circuit_open"


class SourceStatus(str, Enum):
    """Execution outcome status for a single source in a search."""

    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"
    TIMEOUT = "timeout"
    SKIPPED_QUERY_MISMATCH = "skipped_query_mismatch"
    SKIPPED_UNCONFIGURED = "skipped_unconfigured"
    SKIPPED_CIRCUIT_OPEN = "skipped_circuit_open"


class SearchStatus(str, Enum):
    """Aggregate verdict for a multi-source search."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    EMPTY = "empty"


@dataclass(frozen=True)
class SourceSpec:
    """Canonical metadata for one UK government data source."""

    source_id: SourceId
    flag: DataSources
    display_name: str
    query_param: str
    result_fields: tuple[str, ...]
    ui_tab: str
    query_requirement: QueryRequirement
    auth_requirement: AuthRequirement
    default_web_enabled: bool
    category: str


@dataclass(frozen=True)
class SourceOutcome:
    """Structured per-source outcome returned from a unified search."""

    source: SourceId
    status: SourceStatus
    count: int = 0
    error: Optional[str] = None
    error_code: Optional[ErrorCode] = None
    elapsed_ms: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source.value,
            "status": self.status.value,
            "count": self.count,
            "error": self.error,
            "error_code": self.error_code.value if self.error_code else None,
            "elapsed_ms": self.elapsed_ms,
        }


SOURCE_REGISTRY: tuple[SourceSpec, ...] = (
    SourceSpec(
        source_id=SourceId.COMPANIES_HOUSE,
        flag=DataSources.COMPANIES_HOUSE,
        display_name="Companies House",
        query_param="companies",
        result_fields=("companies", "officers"),
        ui_tab="companies",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="business",
    ),
    SourceSpec(
        source_id=SourceId.MOT_HISTORY,
        flag=DataSources.MOT_HISTORY,
        display_name="MOT History",
        query_param="vehicles",
        result_fields=("vehicles",),
        ui_tab="vehicles",
        query_requirement=QueryRequirement.VEHICLE_REG_ONLY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="vehicles",
    ),
    SourceSpec(
        source_id=SourceId.BAILII,
        flag=DataSources.BAILII,
        display_name="BAILII Legal",
        query_param="legal",
        result_fields=("legal_cases",),
        ui_tab="legal",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="legal",
    ),
    SourceSpec(
        source_id=SourceId.CONTRACTS_FINDER,
        flag=DataSources.CONTRACTS_FINDER,
        display_name="Contracts Finder",
        query_param="contracts",
        result_fields=("contracts",),
        ui_tab="contracts",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="business",
    ),
    SourceSpec(
        source_id=SourceId.CHARITY_COMMISSION,
        flag=DataSources.CHARITY_COMMISSION,
        display_name="Charity Commission",
        query_param="charities",
        result_fields=("charities",),
        ui_tab="charities",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="business",
    ),
    SourceSpec(
        source_id=SourceId.FCA_REGISTER,
        flag=DataSources.FCA_REGISTER,
        display_name="FCA Register",
        query_param="fca",
        result_fields=("fca_firms", "fca_individuals"),
        ui_tab="fca",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="financial",
    ),
    SourceSpec(
        source_id=SourceId.DVLA_VEHICLE,
        flag=DataSources.DVLA_VEHICLE,
        display_name="DVLA Vehicle",
        query_param="dvla",
        result_fields=("vehicles",),
        ui_tab="vehicles",
        query_requirement=QueryRequirement.VEHICLE_REG_ONLY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="vehicles",
    ),
    SourceSpec(
        source_id=SourceId.ELECTORAL_COMMISSION,
        flag=DataSources.ELECTORAL_COMMISSION,
        display_name="Electoral Commission",
        query_param="electoral",
        result_fields=("donations",),
        ui_tab="donations",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="political",
    ),
    SourceSpec(
        source_id=SourceId.POLICE_DATA,
        flag=DataSources.POLICE_DATA,
        display_name="Police Data",
        query_param="police",
        result_fields=("crimes",),
        ui_tab="crimes",
        query_requirement=QueryRequirement.POSTCODE_ONLY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=False,
        category="location",
    ),
    SourceSpec(
        source_id=SourceId.INSOLVENCY_SERVICE,
        flag=DataSources.INSOLVENCY_SERVICE,
        display_name="Insolvency Service",
        query_param="insolvency",
        result_fields=("insolvency_records",),
        ui_tab="insolvency",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="regulatory",
    ),
    SourceSpec(
        source_id=SourceId.DISQUALIFIED_DIRECTORS,
        flag=DataSources.DISQUALIFIED_DIRECTORS,
        display_name="Disqualified Directors",
        query_param="disqualified",
        result_fields=("disqualified_directors",),
        ui_tab="disqualified",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=True,
        category="regulatory",
    ),
    SourceSpec(
        source_id=SourceId.PSC_REGISTER,
        flag=DataSources.PSC_REGISTER,
        display_name="PSC Register",
        query_param="psc",
        result_fields=("psc_records",),
        ui_tab="officers",
        query_requirement=QueryRequirement.COMPANY_NUMBER_ONLY,
        auth_requirement=AuthRequirement.OPTIONAL,
        default_web_enabled=False,
        category="business",
    ),
    SourceSpec(
        source_id=SourceId.LAND_REGISTRY,
        flag=DataSources.LAND_REGISTRY,
        display_name="HM Land Registry",
        query_param="land_registry",
        result_fields=("property_transactions",),
        ui_tab="property",
        query_requirement=QueryRequirement.POSTCODE_ONLY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=False,
        category="location",
    ),
    SourceSpec(
        source_id=SourceId.UK_SANCTIONS,
        flag=DataSources.UK_SANCTIONS,
        display_name="UK Sanctions List",
        query_param="sanctions",
        result_fields=("sanctioned_entities",),
        ui_tab="sanctions",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="regulatory",
    ),
    SourceSpec(
        source_id=SourceId.FOOD_STANDARDS,
        flag=DataSources.FOOD_STANDARDS,
        display_name="Food Standards Agency",
        query_param="food",
        result_fields=("food_establishments",),
        ui_tab="food",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=False,
        category="location",
    ),
    SourceSpec(
        source_id=SourceId.GAZETTE,
        flag=DataSources.GAZETTE,
        display_name="The Gazette",
        query_param="gazette",
        result_fields=("gazette_notices",),
        ui_tab="gazette",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=True,
        category="legal",
    ),
    SourceSpec(
        source_id=SourceId.CQC,
        flag=DataSources.CQC,
        display_name="CQC Healthcare",
        query_param="cqc",
        result_fields=("cqc_locations",),
        ui_tab="cqc",
        query_requirement=QueryRequirement.ANY,
        auth_requirement=AuthRequirement.NONE,
        default_web_enabled=False,
        category="location",
    ),
)

SOURCE_BY_ID: dict[SourceId, SourceSpec] = {spec.source_id: spec for spec in SOURCE_REGISTRY}
SOURCE_BY_FLAG: dict[DataSources, SourceSpec] = {spec.flag: spec for spec in SOURCE_REGISTRY}
SOURCE_BY_QUERY_PARAM: dict[str, SourceSpec] = {
    spec.query_param: spec for spec in SOURCE_REGISTRY
}


def classify_query(query: str) -> QueryKind:
    """Classify a raw user query into its canonical ``QueryKind``."""
    stripped = query.strip()
    if not stripped:
        return QueryKind.GENERAL
    if is_uk_postcode(stripped):
        return QueryKind.POSTCODE
    if is_uk_company_number(stripped):
        return QueryKind.COMPANY_NUMBER
    if is_uk_vehicle_registration(stripped):
        return QueryKind.VEHICLE_REG
    return QueryKind.GENERAL


def query_matches_requirement(
    query_requirement: QueryRequirement,
    query_kind: QueryKind,
) -> bool:
    """Pure compatibility predicate between a source's query requirement and a query kind."""
    if query_requirement == QueryRequirement.ANY:
        return True
    if query_requirement == QueryRequirement.POSTCODE_ONLY:
        return query_kind == QueryKind.POSTCODE
    if query_requirement == QueryRequirement.VEHICLE_REG_ONLY:
        return query_kind == QueryKind.VEHICLE_REG
    if query_requirement == QueryRequirement.COMPANY_NUMBER_ONLY:
        return query_kind == QueryKind.COMPANY_NUMBER
    return False


def decide_source_dispatch(
    query_requirement: QueryRequirement,
    auth_requirement: AuthRequirement,
    query_kind: QueryKind,
    has_api_key: bool,
    circuit_state: CircuitState,
) -> DispatchDecision:
    """Pure finite decision table for whether an enabled source should run or be skipped."""
    if not query_matches_requirement(query_requirement, query_kind):
        return DispatchDecision.SKIP_QUERY_MISMATCH
    if auth_requirement == AuthRequirement.REQUIRED and not has_api_key:
        return DispatchDecision.SKIP_UNCONFIGURED
    if circuit_state == CircuitState.OPEN:
        return DispatchDecision.SKIP_CIRCUIT_OPEN
    return DispatchDecision.RUN


def dispatch_decision_to_skip_status(decision: DispatchDecision) -> SourceStatus:
    """Map a non-RUN ``DispatchDecision`` to its corresponding skipped ``SourceStatus``."""
    if decision == DispatchDecision.SKIP_QUERY_MISMATCH:
        return SourceStatus.SKIPPED_QUERY_MISMATCH
    if decision == DispatchDecision.SKIP_UNCONFIGURED:
        return SourceStatus.SKIPPED_UNCONFIGURED
    if decision == DispatchDecision.SKIP_CIRCUIT_OPEN:
        return SourceStatus.SKIPPED_CIRCUIT_OPEN
    return SourceStatus.EMPTY


def classify_search_status(
    has_succeeded: bool,
    has_failed: bool,
    has_results: bool,
) -> SearchStatus:
    """Pure finite verdict table summarizing a multi-source search.

    - ``PARTIAL`` iff at least one source succeeded AND at least one source failed.
    - ``FAILED`` iff at least one source failed and none succeeded.
    - ``COMPLETE`` iff no source failed and at least one result was returned.
    - ``EMPTY`` iff no source failed and zero results were returned.
    """
    if has_failed and has_succeeded:
        return SearchStatus.PARTIAL
    if has_failed:
        return SearchStatus.FAILED
    if has_results:
        return SearchStatus.COMPLETE
    return SearchStatus.EMPTY


def enabled_source_specs(flags: DataSources) -> list[SourceSpec]:
    """Return canonical ``SourceSpec`` entries enabled by ``flags`` in registry order."""
    return [spec for spec in SOURCE_REGISTRY if spec.flag in flags]
