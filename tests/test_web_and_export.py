"""FastAPI web endpoints and Exporter XSS/completeness tests."""

import csv
import json
from datetime import date, datetime, timezone
from io import StringIO

import pytest
from fastapi.testclient import TestClient

from uk_osint_nexus.api.base import APIError
from uk_osint_nexus.api.charity_commission import Charity
from uk_osint_nexus.api.companies_house_extended import (
    DisqualifiedDirector,
    PersonWithSignificantControl,
)
from uk_osint_nexus.api.cqc import CQCLocation
from uk_osint_nexus.api.electoral_commission import PoliticalDonation
from uk_osint_nexus.api.fca_register import FCAFirm, FCAIndividual
from uk_osint_nexus.api.food_standards import FoodEstablishment
from uk_osint_nexus.api.gazette import GazetteNotice
from uk_osint_nexus.api.insolvency_service import InsolvencyRecord
from uk_osint_nexus.api.land_registry import PropertyTransaction
from uk_osint_nexus.api.police_data import Crime
from uk_osint_nexus.api.uk_sanctions import SanctionedEntity
from uk_osint_nexus.core.search import UnifiedSearchResult
from uk_osint_nexus.export.exporter import Exporter, ExportFormat, _csv_safe, _safe_http_url
from uk_osint_nexus.models.entities import Company, Contract, LegalCase, Officer, Vehicle
from uk_osint_nexus.primitives.resilience import ErrorCode
from uk_osint_nexus.primitives.sources import SearchStatus, SourceId, SourceOutcome, SourceStatus
from uk_osint_nexus.web import server


def test_exporter_escapes_xss_and_exports_all_sources():
    xss = '<script>alert("xss")</script>'
    result = UnifiedSearchResult(
        query=xss,
        timestamp=datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc),
        search_status=SearchStatus.PARTIAL,
        companies=[Company(company_number="00000001", company_name=f"Evil {xss} Ltd")],
        officers=[Officer(name="Jane O'Reilly", role="director", company_number="00000001")],
        legal_cases=[
            LegalCase(
                case_name=f"Case {xss}",
                full_text_url="javascript:alert(1)",
            )
        ],
        charities=[
            Charity(
                charity_number=999,
                charity_name="Relief Trust",
                date_of_registration=date(2020, 1, 1),
            )
        ],
        fca_firms=[FCAFirm(firm_reference_number="123456", firm_name="Example Bank")],
        disqualified_directors=[DisqualifiedDirector(name="Bad Actor")],
        sanctioned_entities=[
            SanctionedEntity(name="Target X", entity_type="Individual", regime="Test")
        ],
        errors={"gazette": f"upstream {xss}"},
    )
    exporter = Exporter()

    # HTML must escape raw script tags and drop javascript: URLs
    html_out = exporter.export_search_result(result, ExportFormat.HTML)
    assert "<script>" not in html_out
    assert "&lt;script&gt;" in html_out
    assert "javascript:alert(1)" not in html_out
    assert "Relief Trust" in html_out
    assert "Target X" in html_out

    # JSON includes all extended entity types + search_status
    json_data = json.loads(exporter.export_search_result(result, ExportFormat.JSON))
    assert json_data["search_status"] == "partial"
    assert len(json_data["charities"]) == 1
    assert len(json_data["fca_firms"]) == 1
    assert len(json_data["disqualified_directors"]) == 1
    assert len(json_data["sanctioned_entities"]) == 1

    # CSV and Markdown include extended sources too
    csv_out = exporter.export_search_result(result, ExportFormat.CSV)
    assert "=== CHARITIES ===" in csv_out
    assert "=== FCA FIRMS ===" in csv_out
    assert "=== SANCTIONED ENTITIES ===" in csv_out

    md_out = exporter.export_search_result(result, ExportFormat.MARKDOWN)
    assert "## Charities" in md_out
    assert "## Sanctioned Entities" in md_out


def test_web_endpoints_sources_search_errors_and_export(monkeypatch):
    sample_result = UnifiedSearchResult(
        query="Acme",
        timestamp=datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc),
        search_status=SearchStatus.PARTIAL,
        companies=[Company(company_number="01234567", company_name="Acme Ltd")],
        officers=[Officer(name="Jane Smith", role="director", company_number="01234567")],
        errors={"gazette": "HTTP 503"},
        source_outcomes=[
            SourceOutcome(source=SourceId.COMPANIES_HOUSE, status=SourceStatus.OK, count=2),
            SourceOutcome(
                source=SourceId.GAZETTE,
                status=SourceStatus.ERROR,
                error="HTTP 503",
                error_code=ErrorCode.SERVER_ERROR,
            ),
        ],
    )

    class StubCH:
        async def get_company(self, number: str):
            if number == "404":
                raise APIError("Not found", status_code=404, error_code=ErrorCode.NOT_FOUND)
            raise APIError("Timed out", error_code=ErrorCode.TIMEOUT)

    class StubSearch:
        async def search(self, _query: str, _options=None):
            return sample_result

        def _get_companies_house(self):
            return StubCH()

        async def close(self):
            return None

    monkeypatch.setattr(server, "get_search", lambda: StubSearch())

    with TestClient(server.app) as client:
        # 1. Index page renders and includes state.js + error banner + cancel button
        idx = client.get("/")
        assert idx.status_code == 200
        assert "/static/js/state.js" in idx.text
        assert "search-error-banner" in idx.text
        assert "cancel-search-btn" in idx.text

        # 2. Canonical /api/sources exposes all 17 sources
        sources_resp = client.get("/api/sources")
        assert sources_resp.status_code == 200
        assert sources_resp.json()["total"] == 17

        # 3. /api/search rejects all-disabled sources with 400
        disable_all = {
            "q": "Acme",
            "companies": "false",
            "vehicles": "false",
            "legal": "false",
            "contracts": "false",
            "charities": "false",
            "fca": "false",
            "dvla": "false",
            "electoral": "false",
            "police": "false",
            "insolvency": "false",
            "disqualified": "false",
            "psc": "false",
            "land_registry": "false",
            "sanctions": "false",
            "food": "false",
            "gazette": "false",
            "cqc": "false",
        }
        assert client.get("/api/search", params=disable_all).status_code == 400

        # 4. /api/search returns partial status, outcomes, errors, and Officer correlations
        search_resp = client.get("/api/search", params={"q": "Acme"})
        assert search_resp.status_code == 200
        body = search_resp.json()
        assert body["search_status"] == "partial"
        assert body["errors"] == {"gazette": "HTTP 503"}
        assert len(body["source_outcomes"]) == 2
        assert len(body["correlations"]) == 1
        assert body["correlations"][0]["link_type"] == "director_of"

        # 5. /api/company maps APIError cleanly (404 -> 404, TIMEOUT -> 504)
        assert client.get("/api/company/404").status_code == 404
        assert client.get("/api/company/999").status_code == 504

        # 6. /api/export returns proper application/json media_type for all formats
        exp = client.get("/api/export", params={"q": "Acme", "format": "csv"})
        assert exp.status_code == 200
        assert exp.headers["content-type"].startswith("application/json")
        assert "=== COMPANIES ===" in exp.json()["content"]

        # 7. Blank/whitespace-only queries rejected with HTTP 400 across search/export/legal
        assert client.get("/api/search", params={"q": "   "}).status_code == 400
        assert client.get("/api/export", params={"q": "\t \n", "format": "json"}).status_code == 400
        assert client.get("/api/legal", params={"q": "   "}).status_code == 400

        # 8. Invalid / injection company_number payloads rejected with HTTP 400
        for bad_num in (
            "   ",
            "INVALID",
            "01234567;drop",
            "123&x=1",
            "1234567890",
            "01234567%3Fx=1",
            "01234567%23frag",
            "..%5Cofficers",
        ):
            resp = client.get(f"/api/company/{bad_num}")
            assert resp.status_code == 400, f"Expected 400 for {bad_num!r}, got {resp.status_code}"
        assert client.get("/api/company/..%2Fofficers").status_code in (400, 404)


def test_exporter_csv_formula_injection_and_all_18_entity_lists():
    """Verify CSV formula neutralization, case-insensitive URL check, and 18/18 HTML/MD coverage."""
    # 1. Direct _csv_safe unit assertions
    for dangerous in (
        "=cmd|' /C calc'!A0",
        "+1+1",
        "-2+3",
        "@SUM(A1:A2)",
        "\t=1+1",
        "\r=1+1",
        "   =HYPERLINK(\"http://evil\")",
        "  +cmd",
        "  -10",
        "  @foo",
        "\n=1+1",
    ):
        safe = _csv_safe(dangerous)
        assert safe.startswith("'"), f"Expected leading quote for {dangerous!r}, got {safe!r}"
    assert _csv_safe("Acme Ltd") == "Acme Ltd"
    assert _csv_safe(None) == ""
    assert _csv_safe("") == ""

    # 2. Case-insensitive _safe_http_url
    assert _safe_http_url("HTTPS://www.bailii.org/case/1") == "HTTPS://www.bailii.org/case/1"
    assert _safe_http_url("Http://example.com/x") == "Http://example.com/x"
    assert _safe_http_url("JAVASCRIPT:alert(1)") is None
    assert _safe_http_url("DATA:text/html,<script>") is None

    # 3. Full 18-collection export coverage across JSON, CSV, Markdown, and HTML
    xss = "<script>alert(1)</script>"
    result = UnifiedSearchResult(
        query="FullCoverage",
        timestamp=datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc),
        search_status=SearchStatus.COMPLETE,
        companies=[Company(company_number="00000001", company_name="=EVIL_COMPANY_FORMULA")],
        officers=[Officer(name="+EVIL_OFFICER", role="director", company_number="00000001")],
        vehicles=[Vehicle(registration_number="AB12CDE", make="FORD", mot_status="PASSED")],
        legal_cases=[
            LegalCase(
                case_name="Case One",
                full_text_url="HTTPS://www.bailii.org/uk/cases/1.html",
            )
        ],
        contracts=[Contract(notice_id="N1", title="Cloud Deal", awarded_value=50000.0)],
        charities=[Charity(charity_number=101, charity_name="Help Trust")],
        fca_firms=[FCAFirm(firm_reference_number="FRN1", firm_name=f"Bank {xss}")],
        fca_individuals=[
            FCAIndividual(individual_reference_number="IRN1", name="FCA Person", firm_name="Bank")
        ],
        donations=[
            PoliticalDonation(
                donor_name="  =DONOR_FORMULA",
                recipient_name="Party X",
                amount=12000.0,
                donation_type="Cash",
                accepted_date=date(2024, 1, 2),
            )
        ],
        crimes=[Crime(category="theft", street_name="High Street", month="2024-02")],
        insolvency_records=[InsolvencyRecord(surname="DOE", forenames="Jane", case_type="IVA")],
        disqualified_directors=[
            DisqualifiedDirector(name="Disq Person", reason="unfit", company_names=["FailCo"])
        ],
        psc_records=[
            PersonWithSignificantControl(
                company_number="00000001",
                name="PSC Owner",
                kind="individual",
                notified_on=date(2021, 5, 1),
                natures_of_control=["ownership-of-shares-75-to-100-percent"],
            )
        ],
        property_transactions=[
            PropertyTransaction(
                full_address="10 Downing St",
                price=500000,
                property_type_name="Terraced",
                tenure_name="Freehold",
                transaction_date=date(2023, 6, 1),
            )
        ],
        sanctioned_entities=[SanctionedEntity(name="Sanctioned Target", entity_type="Individual")],
        food_establishments=[
            FoodEstablishment(business_name="Corner Cafe", rating_value="5", postcode="SW1A 1AA")
        ],
        gazette_notices=[GazetteNotice(title="Gazette Notice 1", notice_type="Insolvency")],
        cqc_locations=[
            CQCLocation(
                location_id="1-1",
                name="St Jude Care",
                provider_name="Care Group",
                overall_rating="Good",
                postcode="SW1A 1AA",
            )
        ],
    )
    exporter = Exporter()

    # CSV neutralizes formulas in exported rows
    csv_out = exporter.export_search_result(result, ExportFormat.CSV)
    assert "'=EVIL_COMPANY_FORMULA" in csv_out
    assert "'+EVIL_OFFICER" in csv_out
    assert "'  =DONOR_FORMULA" in csv_out
    # Parse each section's rows with csv.reader to verify no cell starts with dangerous formula char
    for line in csv_out.splitlines():
        if not line or line.startswith("=== "):
            continue
        parsed_row = next(csv.reader(StringIO(line)))
        for cell in parsed_row:
            if cell:
                assert not cell.lstrip().startswith(("=", "+", "-", "@")), (
                    f"Unescaped CSV formula cell: {cell!r}"
                )

    # Markdown includes PSC records (all 18 sections!)
    md_out = exporter.export_search_result(result, ExportFormat.MARKDOWN)
    assert "## Persons with Significant Control (PSC)" in md_out
    assert "PSC Owner" in md_out

    # HTML includes all 18 entity sections, escapes XSS, and preserves uppercase HTTPS:// link
    html_out = exporter.export_search_result(result, ExportFormat.HTML)
    assert "<script>" not in html_out
    assert "&lt;script&gt;" in html_out
    assert 'href="HTTPS://www.bailii.org/uk/cases/1.html"' in html_out
    for expected_heading in (
        "<h2>Companies</h2>",
        "<h2>Officers/Directors</h2>",
        "<h2>Vehicles</h2>",
        "<h2>Legal Cases</h2>",
        "<h2>Government Contracts</h2>",
        "<h2>Charities</h2>",
        "<h2>FCA Firms</h2>",
        "<h2>FCA Individuals</h2>",
        "<h2>Political Donations</h2>",
        "<h2>Crimes</h2>",
        "<h2>Sanctioned Entities</h2>",
        "<h2>Insolvency Records</h2>",
        "<h2>Disqualified Directors</h2>",
        "<h2>Persons with Significant Control (PSC)</h2>",
        "<h2>Property Transactions</h2>",
        "<h2>Food Establishments</h2>",
        "<h2>Gazette Notices</h2>",
        "<h2>CQC Locations</h2>",
    ):
        assert expected_heading in html_out, f"Missing HTML section {expected_heading}"


async def test_server_close_search_detaches_singleton_before_await():
    """Verify close_search() detaches module _search even when close() raises."""
    close_calls = 0

    class _FailingSearch:
        async def close(self) -> None:
            nonlocal close_calls
            close_calls += 1
            raise RuntimeError("close failed")

    prev = server._search
    try:
        server._search = _FailingSearch()  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="close failed"):
            await server.close_search()
        assert server._search is None
        assert close_calls == 1

        # Second call is a safe no-op
        await server.close_search()
        assert close_calls == 1
    finally:
        server._search = prev
