"""FastAPI web endpoints and Exporter XSS/completeness tests."""

import json
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from uk_osint_nexus.api.base import APIError
from uk_osint_nexus.api.charity_commission import Charity
from uk_osint_nexus.api.companies_house_extended import DisqualifiedDirector
from uk_osint_nexus.api.fca_register import FCAFirm
from uk_osint_nexus.api.uk_sanctions import SanctionedEntity
from uk_osint_nexus.core.search import UnifiedSearchResult
from uk_osint_nexus.export.exporter import Exporter, ExportFormat
from uk_osint_nexus.models.entities import Company, LegalCase, Officer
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
