"""Unified registry-driven search orchestrator with per-source timeouts."""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Union

from ..api.base import APIError, BaseAPIClient
from ..api.charity_commission import Charity, CharityCommissionClient
from ..api.companies_house import CompaniesHouseClient
from ..api.companies_house_extended import (
    CompaniesHouseExtendedClient,
    DisqualifiedDirector,
    PersonWithSignificantControl,
)
from ..api.contracts_finder import ContractsFinderClient
from ..api.cqc import CQCClient, CQCLocation
from ..api.dvla_vehicle import DVLAVehicle, DVLAVehicleClient
from ..api.electoral_commission import ElectoralCommissionClient, PoliticalDonation
from ..api.fca_register import FCAFirm, FCAIndividual, FCARegisterClient
from ..api.food_standards import FoodEstablishment, FoodStandardsClient
from ..api.gazette import GazetteClient, GazetteNotice
from ..api.insolvency_service import InsolvencyRecord, InsolvencyServiceClient
from ..api.land_registry import LandRegistryClient, PropertyTransaction
from ..api.mot_history import MOTHistoryClient
from ..api.police_data import Crime, PoliceDataClient
from ..api.uk_sanctions import SanctionedEntity, UKSanctionsClient
from ..models.entities import (
    Company,
    Contract,
    EntityType,
    LegalCase,
    Officer,
    SearchResult,
    Vehicle,
)
from ..primitives.parsing import normalize_company_number, normalize_registration, split_person_name
from ..primitives.resilience import ErrorCode
from ..primitives.sources import (
    DataSources,
    DispatchDecision,
    QueryKind,
    SearchStatus,
    SourceId,
    SourceOutcome,
    SourceSpec,
    SourceStatus,
    classify_query,
    classify_search_status,
    decide_source_dispatch,
    dispatch_decision_to_skip_status,
    enabled_source_specs,
)
from ..scrapers.bailii import BAILIIScraper
from ..utils.config import get_config


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class SearchOptions:
    """Options for unified search."""

    sources: DataSources = DataSources.ALL
    max_results_per_source: int = 20
    include_officers: bool = True
    timeout: float = 30.0
    per_source_timeout: Optional[float] = None


@dataclass
class UnifiedSearchResult:
    """Strongly typed results from a unified search across all 17 UK gov sources."""

    query: str
    timestamp: datetime = field(default_factory=_utc_now)
    query_kind: QueryKind = QueryKind.GENERAL
    search_status: SearchStatus = SearchStatus.EMPTY

    companies: list[Company] = field(default_factory=list)
    officers: list[Officer] = field(default_factory=list)
    vehicles: list[Union[Vehicle, DVLAVehicle]] = field(default_factory=list)
    legal_cases: list[LegalCase] = field(default_factory=list)
    contracts: list[Contract] = field(default_factory=list)
    charities: list[Charity] = field(default_factory=list)
    fca_firms: list[FCAFirm] = field(default_factory=list)
    fca_individuals: list[FCAIndividual] = field(default_factory=list)
    donations: list[PoliticalDonation] = field(default_factory=list)
    crimes: list[Crime] = field(default_factory=list)
    insolvency_records: list[InsolvencyRecord] = field(default_factory=list)
    disqualified_directors: list[DisqualifiedDirector] = field(default_factory=list)
    psc_records: list[PersonWithSignificantControl] = field(default_factory=list)
    property_transactions: list[PropertyTransaction] = field(default_factory=list)
    sanctioned_entities: list[SanctionedEntity] = field(default_factory=list)
    food_establishments: list[FoodEstablishment] = field(default_factory=list)
    gazette_notices: list[GazetteNotice] = field(default_factory=list)
    cqc_locations: list[CQCLocation] = field(default_factory=list)

    errors: dict[str, str] = field(default_factory=dict)
    source_outcomes: list[SourceOutcome] = field(default_factory=list)

    @property
    def total_results(self) -> int:
        """Total number of results across all sources."""
        return (
            len(self.companies)
            + len(self.officers)
            + len(self.vehicles)
            + len(self.legal_cases)
            + len(self.contracts)
            + len(self.charities)
            + len(self.fca_firms)
            + len(self.fca_individuals)
            + len(self.donations)
            + len(self.crimes)
            + len(self.insolvency_records)
            + len(self.disqualified_directors)
            + len(self.psc_records)
            + len(self.property_transactions)
            + len(self.sanctioned_entities)
            + len(self.food_establishments)
            + len(self.gazette_notices)
            + len(self.cqc_locations)
        )

    @property
    def has_results(self) -> bool:
        """Check if any results were found."""
        return self.total_results > 0

    def to_search_results(self) -> list[SearchResult]:
        """Convert core entity results to ``SearchResult`` objects for correlation."""
        results: list[SearchResult] = []
        for company in self.companies:
            results.append(
                SearchResult(
                    entity_type=EntityType.COMPANY,
                    source=company.source,
                    entity=company,
                    matched_query=self.query,
                )
            )
        for officer in self.officers:
            results.append(
                SearchResult(
                    entity_type=EntityType.PERSON,
                    source=officer.source,
                    entity=officer,
                    matched_query=self.query,
                )
            )
        for vehicle in self.vehicles:
            if isinstance(vehicle, Vehicle):
                results.append(
                    SearchResult(
                        entity_type=EntityType.VEHICLE,
                        source=vehicle.source,
                        entity=vehicle,
                        matched_query=self.query,
                    )
                )
        for case in self.legal_cases:
            results.append(
                SearchResult(
                    entity_type=EntityType.LEGAL_CASE,
                    source=case.source,
                    entity=case,
                    matched_query=self.query,
                )
            )
        for contract in self.contracts:
            results.append(
                SearchResult(
                    entity_type=EntityType.CONTRACT,
                    source=contract.source,
                    entity=contract,
                    matched_query=self.query,
                )
            )
        return results


@dataclass
class _SourceRunOutput:
    outcome: SourceOutcome
    buckets: dict[str, list[Any]] = field(default_factory=dict)


class UnifiedSearch:
    """Registry-driven unified search across all 17 UK OSINT data sources."""

    def __init__(
        self,
        companies_house_key: Optional[str] = None,
        mot_history_key: Optional[str] = None,
        charity_commission_key: Optional[str] = None,
        fca_key: Optional[str] = None,
        fca_email: Optional[str] = None,
        dvla_key: Optional[str] = None,
    ):
        config = get_config()
        self._ch_key = companies_house_key or config.companies_house_api_key
        self._mot_key = mot_history_key or config.mot_history_api_key
        self._charity_key = charity_commission_key or config.charity_commission_api_key
        self._fca_key = fca_key or config.fca_api_key
        self._fca_email = fca_email or config.fca_email
        self._dvla_key = dvla_key or config.dvla_api_key

        self._clients: dict[SourceId, BaseAPIClient] = {}
        self._client_factories: dict[SourceId, Callable[[], BaseAPIClient]] = {
            SourceId.COMPANIES_HOUSE: lambda: CompaniesHouseClient(api_key=self._ch_key),
            SourceId.MOT_HISTORY: lambda: MOTHistoryClient(api_key=self._mot_key),
            SourceId.BAILII: lambda: BAILIIScraper(),
            SourceId.CONTRACTS_FINDER: lambda: ContractsFinderClient(),
            SourceId.CHARITY_COMMISSION: lambda: CharityCommissionClient(
                api_key=self._charity_key
            ),
            SourceId.FCA_REGISTER: lambda: FCARegisterClient(
                api_key=self._fca_key,
                email=self._fca_email,
            ),
            SourceId.DVLA_VEHICLE: lambda: DVLAVehicleClient(api_key=self._dvla_key),
            SourceId.ELECTORAL_COMMISSION: lambda: ElectoralCommissionClient(),
            SourceId.POLICE_DATA: lambda: PoliceDataClient(),
            SourceId.INSOLVENCY_SERVICE: lambda: InsolvencyServiceClient(),
            SourceId.DISQUALIFIED_DIRECTORS: lambda: CompaniesHouseExtendedClient(
                api_key=self._ch_key
            ),
            SourceId.PSC_REGISTER: lambda: self._get_companies_house_extended(),
            SourceId.LAND_REGISTRY: lambda: LandRegistryClient(),
            SourceId.UK_SANCTIONS: lambda: UKSanctionsClient(),
            SourceId.FOOD_STANDARDS: lambda: FoodStandardsClient(),
            SourceId.GAZETTE: lambda: GazetteClient(),
            SourceId.CQC: lambda: CQCClient(),
        }

    def get_client(self, source_id: SourceId) -> BaseAPIClient:
        """Lazily construct and return the client for ``source_id``."""
        client = self._clients.get(source_id)
        if client is None:
            client = self._client_factories[source_id]()
            self._clients[source_id] = client
        return client

    def _get_companies_house(self) -> CompaniesHouseClient:
        client = self.get_client(SourceId.COMPANIES_HOUSE)
        assert isinstance(client, CompaniesHouseClient)
        return client

    def _get_companies_house_extended(self) -> CompaniesHouseExtendedClient:
        client = self._clients.get(SourceId.DISQUALIFIED_DIRECTORS)
        if client is None:
            client = CompaniesHouseExtendedClient(api_key=self._ch_key)
            self._clients[SourceId.DISQUALIFIED_DIRECTORS] = client
        assert isinstance(client, CompaniesHouseExtendedClient)
        return client

    def _get_mot_history(self) -> MOTHistoryClient:
        client = self.get_client(SourceId.MOT_HISTORY)
        assert isinstance(client, MOTHistoryClient)
        return client

    def _get_bailii(self) -> BAILIIScraper:
        client = self.get_client(SourceId.BAILII)
        assert isinstance(client, BAILIIScraper)
        return client

    def _get_contracts_finder(self) -> ContractsFinderClient:
        client = self.get_client(SourceId.CONTRACTS_FINDER)
        assert isinstance(client, ContractsFinderClient)
        return client

    def _has_credentials_for(self, source_id: SourceId) -> bool:
        if source_id in (
            SourceId.COMPANIES_HOUSE,
            SourceId.DISQUALIFIED_DIRECTORS,
            SourceId.PSC_REGISTER,
        ):
            return bool(self._ch_key)
        if source_id == SourceId.MOT_HISTORY:
            return bool(self._mot_key)
        if source_id == SourceId.CHARITY_COMMISSION:
            return bool(self._charity_key)
        if source_id == SourceId.FCA_REGISTER:
            return bool(self._fca_key and self._fca_email)
        if source_id == SourceId.DVLA_VEHICLE:
            return bool(self._dvla_key)
        return True

    async def close(self) -> None:
        """Close all instantiated HTTP clients safely."""
        unique_clients = list({id(c): c for c in self._clients.values()}.values())
        self._clients.clear()
        if unique_clients:
            await asyncio.gather(*(c.close() for c in unique_clients), return_exceptions=True)

    async def search(
        self,
        query: str,
        options: Optional[SearchOptions] = None,
    ) -> UnifiedSearchResult:
        """Search all enabled sources with per-source timeouts and partial-failure preservation."""
        if options is None:
            options = SearchOptions()

        query_kind = classify_query(query)
        result = UnifiedSearchResult(query=query, query_kind=query_kind)
        specs = enabled_source_specs(options.sources)
        if not specs:
            return result

        per_source_timeout = (
            options.per_source_timeout
            if options.per_source_timeout is not None
            else options.timeout
        )

        outputs = await asyncio.gather(
            *(
                self._run_source(spec, query, query_kind, options, per_source_timeout)
                for spec in specs
            )
        )

        succeeded_count = 0
        failed_count = 0
        for output in outputs:
            result.source_outcomes.append(output.outcome)
            for bucket_name, items in output.buckets.items():
                getattr(result, bucket_name).extend(items)
            if output.outcome.status in (
                SourceStatus.ERROR,
                SourceStatus.TIMEOUT,
                SourceStatus.SKIPPED_CIRCUIT_OPEN,
            ):
                failed_count += 1
                if output.outcome.error:
                    result.errors[output.outcome.source.value] = output.outcome.error
            elif output.outcome.status in (SourceStatus.OK, SourceStatus.EMPTY):
                succeeded_count += 1
                # Surface partial sub-call errors (e.g., officers failed while companies succeeded)
                if output.outcome.error:
                    failed_count += 1
                    result.errors[output.outcome.source.value] = output.outcome.error

        result.search_status = classify_search_status(
            has_succeeded=succeeded_count > 0,
            has_failed=failed_count > 0,
            has_results=result.has_results,
        )
        return result

    async def _run_source(
        self,
        spec: SourceSpec,
        query: str,
        query_kind: QueryKind,
        options: SearchOptions,
        timeout_seconds: float,
    ) -> _SourceRunOutput:
        """Dispatch, timeout-bound, and record structured outcome for one source."""
        client = self.get_client(spec.source_id)
        decision = decide_source_dispatch(
            query_requirement=spec.query_requirement,
            auth_requirement=spec.auth_requirement,
            query_kind=query_kind,
            has_api_key=self._has_credentials_for(spec.source_id),
            circuit_state=client.circuit_breaker.state,
        )
        if decision != DispatchDecision.RUN:
            skip_status = dispatch_decision_to_skip_status(decision)
            err_msg = (
                f"{spec.display_name}: circuit breaker is open"
                if decision == DispatchDecision.SKIP_CIRCUIT_OPEN
                else None
            )
            err_code = (
                ErrorCode.CIRCUIT_OPEN
                if decision == DispatchDecision.SKIP_CIRCUIT_OPEN
                else None
            )
            return _SourceRunOutput(
                outcome=SourceOutcome(
                    source=spec.source_id,
                    status=skip_status,
                    count=0,
                    error=err_msg,
                    error_code=err_code,
                    elapsed_ms=0,
                )
            )

        started = time.monotonic()
        try:
            buckets, sub_error = await asyncio.wait_for(
                self._execute_source(spec.source_id, client, query, query_kind, options),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError:
            client.circuit_breaker.record_failure(ErrorCode.TIMEOUT)
            elapsed = int((time.monotonic() - started) * 1000)
            return _SourceRunOutput(
                outcome=SourceOutcome(
                    source=spec.source_id,
                    status=SourceStatus.TIMEOUT,
                    count=0,
                    error=f"Timed out after {timeout_seconds}s",
                    error_code=ErrorCode.TIMEOUT,
                    elapsed_ms=elapsed,
                )
            )
        except APIError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            if exc.error_code == ErrorCode.TIMEOUT:
                status = SourceStatus.TIMEOUT
            elif exc.error_code == ErrorCode.CIRCUIT_OPEN:
                status = SourceStatus.SKIPPED_CIRCUIT_OPEN
            else:
                status = SourceStatus.ERROR
            return _SourceRunOutput(
                outcome=SourceOutcome(
                    source=spec.source_id,
                    status=status,
                    count=0,
                    error=str(exc),
                    error_code=exc.error_code,
                    elapsed_ms=elapsed,
                )
            )
        except Exception as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            return _SourceRunOutput(
                outcome=SourceOutcome(
                    source=spec.source_id,
                    status=SourceStatus.ERROR,
                    count=0,
                    error=str(exc),
                    error_code=ErrorCode.UNKNOWN,
                    elapsed_ms=elapsed,
                )
            )

        elapsed = int((time.monotonic() - started) * 1000)
        count = sum(len(items) for items in buckets.values())
        if count > 0:
            status = SourceStatus.OK
        elif sub_error is not None:
            status = SourceStatus.ERROR
        else:
            status = SourceStatus.EMPTY

        return _SourceRunOutput(
            outcome=SourceOutcome(
                source=spec.source_id,
                status=status,
                count=count,
                error=sub_error,
                error_code=ErrorCode.UNKNOWN if (sub_error and count == 0) else None,
                elapsed_ms=elapsed,
            ),
            buckets=buckets,
        )

    async def _execute_source(
        self,
        source_id: SourceId,
        client: BaseAPIClient,
        query: str,
        query_kind: QueryKind,
        options: SearchOptions,
    ) -> tuple[dict[str, list[Any]], Optional[str]]:
        """Execute one source adapter call and return ``(result_buckets, partial_error)``."""
        limit = options.max_results_per_source

        if source_id == SourceId.COMPANIES_HOUSE:
            assert isinstance(client, CompaniesHouseClient)
            buckets: dict[str, list[Any]] = {"companies": [], "officers": []}
            errors: list[str] = []
            error_codes: list[ErrorCode] = []
            try:
                buckets["companies"] = await client.search_companies(query, items_per_page=limit)
            except Exception as exc:
                errors.append(f"companies: {exc}")
                if isinstance(exc, APIError):
                    error_codes.append(exc.error_code)
            if options.include_officers:
                try:
                    buckets["officers"] = await client.search_officers(query, items_per_page=limit)
                except Exception as exc:
                    errors.append(f"officers: {exc}")
                    if isinstance(exc, APIError):
                        error_codes.append(exc.error_code)
            if errors and not buckets["companies"] and not buckets["officers"]:
                code = error_codes[0] if error_codes else ErrorCode.UNKNOWN
                raise APIError("; ".join(errors), error_code=code, source=source_id.value)
            return buckets, "; ".join(errors) if errors else None

        if source_id == SourceId.MOT_HISTORY:
            assert isinstance(client, MOTHistoryClient)
            vehicles = await client.get_vehicle_mot_history(normalize_registration(query))
            return {"vehicles": vehicles}, None

        if source_id == SourceId.BAILII:
            assert isinstance(client, BAILIIScraper)
            cases = await client.search(query, max_results=limit)
            return {"legal_cases": cases}, None

        if source_id == SourceId.CONTRACTS_FINDER:
            assert isinstance(client, ContractsFinderClient)
            contracts = await client.search_contracts(query=query, page_size=limit)
            return {"contracts": contracts}, None

        if source_id == SourceId.CHARITY_COMMISSION:
            assert isinstance(client, CharityCommissionClient)
            charities = await client.search_charities(query, limit=limit)
            return {"charities": charities}, None

        if source_id == SourceId.FCA_REGISTER:
            assert isinstance(client, FCARegisterClient)
            fca_buckets: dict[str, list[Any]] = {"fca_firms": [], "fca_individuals": []}
            fca_errors: list[str] = []
            fca_error_codes: list[ErrorCode] = []
            try:
                fca_buckets["fca_firms"] = await client.search_firms(query, limit=limit)
            except Exception as exc:
                fca_errors.append(f"firms: {exc}")
                if isinstance(exc, APIError):
                    fca_error_codes.append(exc.error_code)
            if options.include_officers:
                try:
                    fca_buckets["fca_individuals"] = await client.search_individuals(
                        query, limit=limit
                    )
                except Exception as exc:
                    fca_errors.append(f"individuals: {exc}")
                    if isinstance(exc, APIError):
                        fca_error_codes.append(exc.error_code)
            if fca_errors and not fca_buckets["fca_firms"] and not fca_buckets["fca_individuals"]:
                code = fca_error_codes[0] if fca_error_codes else ErrorCode.UNKNOWN
                raise APIError("; ".join(fca_errors), error_code=code, source=source_id.value)
            return fca_buckets, "; ".join(fca_errors) if fca_errors else None

        if source_id == SourceId.DVLA_VEHICLE:
            assert isinstance(client, DVLAVehicleClient)
            dvla_vehicles = await client.search(normalize_registration(query))
            return {"vehicles": dvla_vehicles}, None

        if source_id == SourceId.ELECTORAL_COMMISSION:
            assert isinstance(client, ElectoralCommissionClient)
            donations = await client.search_donations(query, rows=limit)
            return {"donations": donations}, None

        if source_id == SourceId.POLICE_DATA:
            assert isinstance(client, PoliceDataClient)
            crimes = await client.get_crimes_by_postcode(query)
            return {"crimes": crimes[:limit]}, None

        if source_id == SourceId.INSOLVENCY_SERVICE:
            assert isinstance(client, InsolvencyServiceClient)
            surname, forenames = split_person_name(query)
            records = await client.search_by_name(surname, forenames)
            return {"insolvency_records": records[:limit]}, None

        if source_id == SourceId.DISQUALIFIED_DIRECTORS:
            assert isinstance(client, CompaniesHouseExtendedClient)
            directors = await client.search_disqualified_officers(query, items_per_page=limit)
            return {"disqualified_directors": directors}, None

        if source_id == SourceId.PSC_REGISTER:
            assert isinstance(client, CompaniesHouseExtendedClient)
            pscs = await client.get_company_pscs(
                normalize_company_number(query),
                items_per_page=limit,
            )
            return {"psc_records": pscs}, None

        if source_id == SourceId.LAND_REGISTRY:
            assert isinstance(client, LandRegistryClient)
            txs = await client.search_by_postcode(query, limit=limit)
            return {"property_transactions": txs}, None

        if source_id == SourceId.UK_SANCTIONS:
            assert isinstance(client, UKSanctionsClient)
            entities = await client.search_by_name(query)
            return {"sanctioned_entities": entities[:limit]}, None

        if source_id == SourceId.FOOD_STANDARDS:
            assert isinstance(client, FoodStandardsClient)
            if query_kind == QueryKind.POSTCODE:
                establishments = await client.search_establishments(
                    postcode=query,
                    page_size=limit,
                )
            else:
                establishments = await client.search_establishments(
                    name=query,
                    page_size=limit,
                )
            return {"food_establishments": establishments}, None

        if source_id == SourceId.GAZETTE:
            assert isinstance(client, GazetteClient)
            notices = await client.search_notices(query, results_per_page=limit)
            return {"gazette_notices": notices}, None

        if source_id == SourceId.CQC:
            assert isinstance(client, CQCClient)
            if query_kind == QueryKind.POSTCODE:
                locations = await client.search_locations(postcode=query, per_page=limit)
            else:
                locations = await client.search_locations(name=query, per_page=limit)
            return {"cqc_locations": locations}, None

        raise ValueError(f"Unsupported source_id: {source_id}")

    # Domain-targeted convenience methods

    async def search_company(self, name_or_number: str) -> UnifiedSearchResult:
        return await self.search(
            name_or_number,
            SearchOptions(sources=DataSources.BUSINESS_EXTENDED, include_officers=True),
        )

    async def search_person(self, name: str) -> UnifiedSearchResult:
        return await self.search(
            name,
            SearchOptions(sources=DataSources.PERSON_DUE_DILIGENCE, include_officers=True),
        )

    async def search_vehicle(self, registration: str) -> UnifiedSearchResult:
        return await self.search(
            registration,
            SearchOptions(sources=DataSources.VEHICLES, include_officers=False),
        )

    async def search_legal(self, query: str) -> UnifiedSearchResult:
        return await self.search(
            query,
            SearchOptions(sources=DataSources.LEGAL, include_officers=False),
        )

    async def search_charity(self, name: str) -> UnifiedSearchResult:
        return await self.search(
            name,
            SearchOptions(sources=DataSources.CHARITY_COMMISSION, include_officers=False),
        )

    async def search_financial(self, name: str) -> UnifiedSearchResult:
        return await self.search(
            name,
            SearchOptions(sources=DataSources.FINANCIAL, include_officers=True),
        )

    async def search_political(self, query: str) -> UnifiedSearchResult:
        return await self.search(
            query,
            SearchOptions(sources=DataSources.POLITICAL, include_officers=False),
        )

    async def search_location(self, postcode: str) -> UnifiedSearchResult:
        return await self.search(
            postcode,
            SearchOptions(
                sources=(
                    DataSources.POLICE_DATA
                    | DataSources.LAND_REGISTRY
                    | DataSources.FOOD_STANDARDS
                    | DataSources.CQC
                ),
                include_officers=False,
            ),
        )

    async def search_property(self, postcode: str) -> UnifiedSearchResult:
        return await self.search(
            postcode,
            SearchOptions(sources=DataSources.PROPERTY, include_officers=False),
        )

    async def search_healthcare(self, query: str) -> UnifiedSearchResult:
        return await self.search(
            query,
            SearchOptions(sources=DataSources.HEALTHCARE, include_officers=False),
        )

    async def search_regulatory(self, name: str) -> UnifiedSearchResult:
        return await self.search(
            name,
            SearchOptions(sources=DataSources.REGULATORY, include_officers=False),
        )

    async def due_diligence(self, name: str) -> UnifiedSearchResult:
        return await self.search(
            name,
            SearchOptions(sources=DataSources.ALL_EXTENDED, include_officers=True, timeout=60.0),
        )

    async def __aenter__(self) -> "UnifiedSearch":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()


__all__ = [
    "DataSources",
    "SearchOptions",
    "UnifiedSearch",
    "UnifiedSearchResult",
]
