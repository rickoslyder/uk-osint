"""FastAPI server for UK OSINT Nexus web interface."""

import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..api.base import APIError
from ..core.correlator import EntityCorrelator
from ..core.search import DataSources, SearchOptions, UnifiedSearch, UnifiedSearchResult
from ..export import Exporter, ExportFormat
from ..models.entities import Vehicle
from ..primitives.resilience import ErrorCode
from ..primitives.sources import SOURCE_REGISTRY

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"
TEMPLATES_DIR = WEB_DIR / "templates"

_search: Optional[UnifiedSearch] = None


def get_search() -> UnifiedSearch:
    """Get or lazily construct the shared search orchestrator."""
    global _search
    if _search is None:
        _search = UnifiedSearch()
    return _search


async def close_search() -> None:
    """Close and release the shared search orchestrator cleanly."""
    global _search
    search, _search = _search, None
    if search is not None:
        await search.close()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage HTTP client pool shutdown cleanly."""
    try:
        yield
    finally:
        await close_search()


app = FastAPI(
    title="UK OSINT Nexus",
    description="Unified UK Open Source Intelligence Tool",
    version="0.1.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


def _require_non_blank_query(q: str) -> str:
    """Strip query whitespace and reject blank queries with HTTP 400."""
    q_clean = q.strip()
    if not q_clean:
        raise HTTPException(status_code=400, detail="Search query must not be blank")
    return q_clean


_COMPANY_NUMBER_PARAM_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9]{1,8}$")


def _validate_company_number_param(company_number: str) -> str:
    """Reject blank or path/query-injection payloads in ``company_number``."""
    cleaned = company_number.strip()
    if not _COMPANY_NUMBER_PARAM_RE.match(cleaned):
        raise HTTPException(status_code=400, detail="Invalid company number")
    return cleaned


def _api_error_to_http_exception(exc: APIError) -> HTTPException:
    """Map structured upstream ``APIError`` to an appropriate HTTP response."""
    status_map = {
        ErrorCode.NOT_FOUND: 404,
        ErrorCode.RATE_LIMITED: 429,
        ErrorCode.TIMEOUT: 504,
        ErrorCode.CIRCUIT_OPEN: 503,
        ErrorCode.AUTH_ERROR: 502,
        ErrorCode.CLIENT_ERROR: 502,
        ErrorCode.SERVER_ERROR: 502,
        ErrorCode.NETWORK_ERROR: 502,
        ErrorCode.PARSE_ERROR: 502,
    }
    status_code = status_map.get(exc.error_code, 502)
    return HTTPException(status_code=status_code, detail=str(exc))


def _sources_from_flags(flag_values: dict[str, bool]) -> DataSources:
    """Build a ``DataSources`` bitflag from canonical web query param flags."""
    sources = DataSources.NONE
    for spec in SOURCE_REGISTRY:
        if flag_values.get(spec.query_param, spec.default_web_enabled):
            sources |= spec.flag
    return sources


def _serialize_search_result(
    result: UnifiedSearchResult,
    *,
    correlate: bool,
) -> dict[str, Any]:
    """Serialize a ``UnifiedSearchResult`` using Pydantic JSON mode."""
    payload: dict[str, Any] = {
        "query": result.query,
        "query_kind": result.query_kind.value,
        "search_status": result.search_status.value,
        "timestamp": result.timestamp.isoformat(),
        "total_results": result.total_results,
        "companies": [c.model_dump(mode="json") for c in result.companies],
        "officers": [o.model_dump(mode="json") for o in result.officers],
        "vehicles": [v.model_dump(mode="json") for v in result.vehicles],
        "legal_cases": [case.model_dump(mode="json") for case in result.legal_cases],
        "contracts": [c.model_dump(mode="json") for c in result.contracts],
        "charities": [c.model_dump(mode="json") for c in result.charities],
        "fca_firms": [f.model_dump(mode="json") for f in result.fca_firms],
        "fca_individuals": [f.model_dump(mode="json") for f in result.fca_individuals],
        "donations": [d.model_dump(mode="json") for d in result.donations],
        "crimes": [cr.model_dump(mode="json") for cr in result.crimes],
        "insolvency_records": [r.model_dump(mode="json") for r in result.insolvency_records],
        "disqualified_directors": [
            d.model_dump(mode="json") for d in result.disqualified_directors
        ],
        "psc_records": [p.model_dump(mode="json") for p in result.psc_records],
        "property_transactions": [
            p.model_dump(mode="json") for p in result.property_transactions
        ],
        "sanctioned_entities": [s.model_dump(mode="json") for s in result.sanctioned_entities],
        "food_establishments": [f.model_dump(mode="json") for f in result.food_establishments],
        "gazette_notices": [g.model_dump(mode="json") for g in result.gazette_notices],
        "cqc_locations": [loc.model_dump(mode="json") for loc in result.cqc_locations],
        "source_outcomes": [outcome.to_dict() for outcome in result.source_outcomes],
        "errors": result.errors,
        "correlations": [],
    }

    if correlate and result.has_results:
        correlator = EntityCorrelator()
        mot_vehicles = [v for v in result.vehicles if isinstance(v, Vehicle)]
        profile = correlator.build_profile(
            name=result.query,
            companies=result.companies,
            officers=result.officers,
            legal_cases=result.legal_cases,
            contracts=result.contracts,
            vehicles=mot_vehicles,
        )
        payload["correlations"] = [
            {
                "source_type": link.source_entity.entity_type.value,
                "target_type": link.target_entity.entity_type.value,
                "link_type": link.link_type,
                "confidence": link.confidence,
                "evidence": link.evidence,
            }
            for link in profile.links
        ]

    return payload


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    """Render main search page."""
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/sources")
async def api_sources() -> JSONResponse:
    """Expose canonical metadata for all 17 UK OSINT data sources."""
    return JSONResponse(
        content={
            "total": len(SOURCE_REGISTRY),
            "sources": [
                {
                    "source_id": spec.source_id.value,
                    "display_name": spec.display_name,
                    "query_param": spec.query_param,
                    "result_fields": list(spec.result_fields),
                    "ui_tab": spec.ui_tab,
                    "query_requirement": spec.query_requirement.value,
                    "auth_requirement": spec.auth_requirement.value,
                    "default_web_enabled": spec.default_web_enabled,
                    "category": spec.category,
                }
                for spec in SOURCE_REGISTRY
            ],
        }
    )


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=1, description="Search query"),
    companies: bool = Query(True, description="Search Companies House"),
    vehicles: bool = Query(True, description="Search MOT History"),
    legal: bool = Query(True, description="Search BAILII"),
    contracts: bool = Query(True, description="Search Contracts Finder"),
    charities: bool = Query(True, description="Search Charity Commission"),
    fca: bool = Query(True, description="Search FCA Register"),
    dvla: bool = Query(True, description="Search DVLA Vehicle"),
    electoral: bool = Query(True, description="Search Electoral Commission"),
    police: bool = Query(False, description="Search Police Data (postcode only)"),
    insolvency: bool = Query(True, description="Search Insolvency Register"),
    disqualified: bool = Query(True, description="Search Disqualified Directors"),
    psc: bool = Query(False, description="Search PSC Register (company number only)"),
    land_registry: bool = Query(False, description="Search Land Registry (postcode only)"),
    sanctions: bool = Query(True, description="Search UK Sanctions List"),
    food: bool = Query(False, description="Search Food Hygiene Ratings"),
    gazette: bool = Query(True, description="Search The Gazette"),
    cqc: bool = Query(False, description="Search CQC Healthcare"),
    max_results: int = Query(20, ge=1, le=100, description="Max results per source"),
    correlate: bool = Query(True, description="Find correlations"),
) -> JSONResponse:
    """Search across enabled UK government data sources."""
    sources = _sources_from_flags(
        {
            "companies": companies,
            "vehicles": vehicles,
            "legal": legal,
            "contracts": contracts,
            "charities": charities,
            "fca": fca,
            "dvla": dvla,
            "electoral": electoral,
            "police": police,
            "insolvency": insolvency,
            "disqualified": disqualified,
            "psc": psc,
            "land_registry": land_registry,
            "sanctions": sanctions,
            "food": food,
            "gazette": gazette,
            "cqc": cqc,
        }
    )

    q_clean = _require_non_blank_query(q)
    if sources == DataSources.NONE:
        raise HTTPException(status_code=400, detail="At least one data source must be enabled")

    options = SearchOptions(sources=sources, max_results_per_source=max_results)
    result = await get_search().search(q_clean, options)
    return JSONResponse(content=_serialize_search_result(result, correlate=correlate))


@app.get("/api/company/{company_number}")
async def api_company(
    company_number: str,
    include_officers: bool = Query(True),
    include_filings: bool = Query(False),
) -> JSONResponse:
    """Get detailed company information."""
    cleaned_number = _validate_company_number_param(company_number)
    ch_client = get_search()._get_companies_house()

    try:
        company = await ch_client.get_company(cleaned_number)
    except APIError as exc:
        raise _api_error_to_http_exception(exc) from exc

    response = company.model_dump(mode="json")

    if include_officers:
        try:
            officers = await ch_client.get_company_officers(cleaned_number)
            response["officers"] = [o.model_dump(mode="json") for o in officers]
        except APIError as exc:
            response["officers"] = []
            response["officers_error"] = str(exc)

    if include_filings:
        try:
            filings = await ch_client.get_company_filing_history(
                cleaned_number, items_per_page=20
            )
            response["filings"] = filings
        except APIError as exc:
            response["filings"] = []
            response["filings_error"] = str(exc)

    return JSONResponse(content=response)


@app.get("/api/vehicle/{registration}")
async def api_vehicle(registration: str) -> JSONResponse:
    """Get vehicle MOT history."""
    mot_client = get_search()._get_mot_history()
    try:
        vehicles = await mot_client.get_vehicle_mot_history(registration)
    except APIError as exc:
        raise _api_error_to_http_exception(exc) from exc

    if not vehicles:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    return JSONResponse(content=vehicles[0].model_dump(mode="json"))


@app.get("/api/legal")
async def api_legal(
    q: str = Query(..., min_length=1, description="Search query"),
    court: Optional[str] = Query(None, description="Court filter"),
    max_results: int = Query(20, ge=1, le=100),
) -> JSONResponse:
    """Search BAILII legal records."""
    q_clean = _require_non_blank_query(q)
    bailii = get_search()._get_bailii()
    try:
        cases = await bailii.search(q_clean, court=court, max_results=max_results)
    except APIError as exc:
        raise _api_error_to_http_exception(exc) from exc

    return JSONResponse(
        content={
            "query": q_clean,
            "court": court,
            "total": len(cases),
            "cases": [c.model_dump(mode="json") for c in cases],
        }
    )


@app.get("/api/contracts")
async def api_contracts(
    q: Optional[str] = Query(None, description="Keyword search"),
    buyer: Optional[str] = Query(None, description="Buyer name"),
    supplier: Optional[str] = Query(None, description="Supplier name"),
    status: Optional[str] = Query(None, description="Status filter"),
    max_results: int = Query(20, ge=1, le=100),
) -> JSONResponse:
    """Search Contracts Finder."""
    cf_client = get_search()._get_contracts_finder()
    try:
        contracts = await cf_client.search_contracts(
            query=q,
            buyer_name=buyer,
            supplier_name=supplier,
            status=status,
            page_size=max_results,
        )
    except APIError as exc:
        raise _api_error_to_http_exception(exc) from exc

    return JSONResponse(
        content={
            "query": q,
            "buyer": buyer,
            "supplier": supplier,
            "status": status,
            "total": len(contracts),
            "contracts": [c.model_dump(mode="json") for c in contracts],
        }
    )


@app.get("/api/export")
async def api_export(
    q: str = Query(..., min_length=1, description="Search query"),
    format: str = Query("json", description="Export format: json, csv, markdown, html"),
    companies: bool = Query(True),
    vehicles: bool = Query(True),
    legal: bool = Query(True),
    contracts: bool = Query(True),
    charities: bool = Query(True),
    fca: bool = Query(True),
    dvla: bool = Query(True),
    electoral: bool = Query(True),
    police: bool = Query(False),
    insolvency: bool = Query(True),
    disqualified: bool = Query(True),
    psc: bool = Query(False),
    land_registry: bool = Query(False),
    sanctions: bool = Query(True),
    food: bool = Query(False),
    gazette: bool = Query(True),
    cqc: bool = Query(False),
    max_results: int = Query(20, ge=1, le=100),
) -> JSONResponse:
    """Export search results in JSON, CSV, Markdown, or HTML inside a JSON envelope."""
    q_clean = _require_non_blank_query(q)
    try:
        export_format = ExportFormat(format.lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid format: {format}") from exc

    sources = _sources_from_flags(
        {
            "companies": companies,
            "vehicles": vehicles,
            "legal": legal,
            "contracts": contracts,
            "charities": charities,
            "fca": fca,
            "dvla": dvla,
            "electoral": electoral,
            "police": police,
            "insolvency": insolvency,
            "disqualified": disqualified,
            "psc": psc,
            "land_registry": land_registry,
            "sanctions": sanctions,
            "food": food,
            "gazette": gazette,
            "cqc": cqc,
        }
    )
    if sources == DataSources.NONE:
        raise HTTPException(status_code=400, detail="At least one data source must be enabled")

    result = await get_search().search(
        q_clean,
        SearchOptions(sources=sources, max_results_per_source=max_results),
    )
    output = Exporter().export_search_result(result, export_format)
    return JSONResponse(content={"format": export_format.value, "content": output})


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "healthy", "version": "0.1.0"}


def run_server(host: str = "0.0.0.0", port: int = 8000, reload: bool = False) -> None:
    """Run the web server."""
    import uvicorn

    uvicorn.run(
        "uk_osint_nexus.web.server:app",
        host=host,
        port=port,
        reload=reload,
    )


if __name__ == "__main__":
    run_server()
