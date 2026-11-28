"""Insolvency Service Individual Insolvency Register client.

URL: https://www.insolvencydirect.bis.gov.uk/IESdatabase/
Authentication: None required
"""

from datetime import date
from typing import Any, Optional

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from ..primitives.parsing import as_list, parse_date, parse_int
from .base import BaseAPIClient


class InsolvencyRecord(BaseModel):
    """An individual insolvency record."""

    source: str = "insolvency_service"
    surname: str
    forenames: Optional[str] = None
    title: Optional[str] = None
    gender: Optional[str] = None
    date_of_birth: Optional[date] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    address_line_3: Optional[str] = None
    town: Optional[str] = None
    postcode: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)
    trading_names: list[str] = Field(default_factory=list)
    case_type: str
    case_number: Optional[str] = None
    case_year: Optional[int] = None
    court: Optional[str] = None
    start_date: Optional[date] = None
    discharge_date: Optional[date] = None
    annulment_date: Optional[date] = None
    status: Optional[str] = None
    restriction_type: Optional[str] = None
    restriction_start: Optional[date] = None
    restriction_end: Optional[date] = None
    insolvency_practitioner: Optional[str] = None
    practitioner_firm: Optional[str] = None
    practitioner_address: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class InsolvencyServiceClient(BaseAPIClient):
    """Client for the Insolvency Service Individual Insolvency Register."""

    BASE_URL = "https://www.insolvencydirect.bis.gov.uk"

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 2.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "insolvency_service"

    def _get_headers(self) -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }

    def _parse_record(self, data: dict[str, Any]) -> InsolvencyRecord:
        """Parse insolvency record from scraped data."""
        return InsolvencyRecord(
            source=self.source_name,
            surname=str(data.get("surname") or ""),
            forenames=data.get("forenames"),
            title=data.get("title"),
            gender=data.get("gender"),
            date_of_birth=parse_date(data.get("dob")),
            address_line_1=data.get("address1"),
            address_line_2=data.get("address2"),
            address_line_3=data.get("address3"),
            town=data.get("town"),
            postcode=data.get("postcode"),
            aliases=[str(a) for a in as_list(data.get("aliases"))],
            trading_names=[str(t) for t in as_list(data.get("trading_names"))],
            case_type=str(data.get("type") or "Unknown"),
            case_number=data.get("case_number"),
            case_year=parse_int(data.get("case_year")),
            court=data.get("court"),
            start_date=parse_date(data.get("start_date")),
            discharge_date=parse_date(data.get("discharge_date")),
            annulment_date=parse_date(data.get("annulment_date")),
            status=data.get("status"),
            restriction_type=data.get("restriction_type"),
            restriction_start=parse_date(data.get("restriction_start")),
            restriction_end=parse_date(data.get("restriction_end")),
            insolvency_practitioner=data.get("practitioner"),
            practitioner_firm=data.get("practitioner_firm"),
            practitioner_address=data.get("practitioner_address"),
            raw_data=data,
        )

    def _parse_results_html(self, html: str) -> list[InsolvencyRecord]:
        """Parse insolvency search result HTML table (pure)."""
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        result_table = soup.find("table", {"class": "results"}) or soup.find("table")
        if not result_table:
            return []

        records: list[InsolvencyRecord] = []
        rows = result_table.find_all("tr")[1:]
        for row in rows:
            cells = row.find_all("td")
            if len(cells) >= 4:
                data: dict[str, Any] = {
                    "surname": cells[0].get_text(strip=True),
                    "forenames": cells[1].get_text(strip=True) or None,
                    "type": cells[2].get_text(strip=True) or "Unknown",
                    "status": cells[3].get_text(strip=True) or None,
                    "start_date": cells[4].get_text(strip=True) if len(cells) > 4 else None,
                }
                records.append(self._parse_record(data))
        return records

    async def search(self, query: str, **kwargs: Any) -> list[InsolvencyRecord]:
        """Search for insolvency records by name."""
        return await self.search_by_name(query, **kwargs)

    async def search_by_name(
        self,
        surname: str,
        forenames: Optional[str] = None,
        include_aliases: bool = True,
    ) -> list[InsolvencyRecord]:
        """Search the Individual Insolvency Register by name (preserves session cookies)."""
        form_data = {
            "surname": surname,
            "forename": forenames or "",
            "includealiases": "1" if include_aliases else "0",
        }

        # Establish session cookies via HTML GET, then POST form on the same pooled AsyncClient
        await self.get_text("/IESdatabase/viewdirectory.asp")
        response_text = await self.post_form("/IESdatabase/viewdebtor-results-t.asp", form_data)
        return self._parse_results_html(response_text)

    async def check_bankruptcy(
        self,
        surname: str,
        forenames: Optional[str] = None,
    ) -> dict[str, Any]:
        """Quick check if someone has bankruptcy records."""
        records = await self.search_by_name(surname, forenames)
        bankruptcies = [r for r in records if r.case_type == "Bankruptcy"]
        ivas = [r for r in records if r.case_type == "IVA"]
        dros = [r for r in records if r.case_type == "DRO"]
        restrictions = [r for r in records if r.case_type in ("BRO", "BRU")]

        return {
            "name": f"{forenames or ''} {surname}".strip(),
            "has_records": len(records) > 0,
            "total_records": len(records),
            "bankruptcies": len(bankruptcies),
            "ivas": len(ivas),
            "dros": len(dros),
            "restrictions": len(restrictions),
            "records": records,
        }
