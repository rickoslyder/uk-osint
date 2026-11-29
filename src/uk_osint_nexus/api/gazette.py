"""The Gazette (London, Edinburgh, Belfast) API client.

API Documentation: https://www.thegazette.co.uk/data
Authentication: None required
"""

import xml.etree.ElementTree as ET
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel

from ..primitives.parsing import parse_date
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class GazetteNotice(BaseModel):
    """A notice from The Gazette."""

    source: str = "gazette"
    notice_id: Optional[str] = None
    notice_code: Optional[str] = None
    notice_type: Optional[str] = None
    notice_category: Optional[str] = None
    title: str
    content: Optional[str] = None
    summary: Optional[str] = None
    edition: Optional[str] = None
    issue_number: Optional[str] = None
    page_number: Optional[str] = None
    publication_date: Optional[date] = None
    content_date: Optional[date] = None
    notice_url: Optional[str] = None
    pdf_url: Optional[str] = None
    debtor_name: Optional[str] = None
    trading_name: Optional[str] = None
    address: Optional[str] = None
    court: Optional[str] = None
    case_number: Optional[str] = None
    company_name: Optional[str] = None
    company_number: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class GazetteClient(BaseAPIClient):
    """Client for The Gazette official notices."""

    BASE_URL = "https://www.thegazette.co.uk"

    NOTICE_TYPES: dict[str, str] = {
        "2903": "Winding-up Petitions",
        "2904": "Winding-up Orders",
        "2905": "Voluntary Arrangements",
        "2906": "Administration",
        "2907": "Receivership",
        "2908": "Bankruptcy Orders",
        "2909": "Bankruptcy Petitions",
        "2450": "Company Incorporation",
        "2451": "Company Strike-off",
        "2452": "Company Name Change",
    }

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "gazette"

    def _parse_notice_from_atom(self, entry: dict[str, Any]) -> GazetteNotice:
        """Parse notice from Atom feed entry."""
        notice_type: Optional[str] = None
        notice_code: Optional[str] = None
        for cat in entry.get("categories", []):
            if cat.get("scheme") == "https://www.thegazette.co.uk/def/publication#702":
                notice_type = cat.get("term")
            elif cat.get("scheme") == "notice-type":
                notice_code = cat.get("term")

        notice_url: Optional[str] = None
        pdf_url: Optional[str] = None
        for link in entry.get("links", []):
            if link.get("type") == "text/html":
                notice_url = link.get("href")
            elif link.get("type") == "application/pdf":
                pdf_url = link.get("href")

        return GazetteNotice(
            source=self.source_name,
            notice_id=entry.get("id"),
            notice_code=notice_code,
            notice_type=notice_type,
            title=str(entry.get("title") or ""),
            summary=entry.get("summary"),
            content=entry.get("content"),
            publication_date=parse_date(entry.get("published")),
            notice_url=notice_url,
            pdf_url=pdf_url,
            raw_data=entry,
        )

    async def search(self, query: str, **kwargs: Any) -> list[GazetteNotice]:
        """Search gazette notices."""
        return await self.search_notices(query, **kwargs)

    async def search_notices(
        self,
        query: str,
        notice_type: Optional[str] = None,
        edition: Optional[str] = None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        page: int = 1,
        results_per_page: int = 20,
    ) -> list[GazetteNotice]:
        """Search gazette notices via Atom feed through shared BaseAPIClient."""
        params: dict[str, Any] = {
            "text": query,
            "start": (page - 1) * results_per_page + 1,
            "results-page-size": results_per_page,
        }
        if notice_type:
            params["categorycode"] = notice_type
        if edition:
            params["edition"] = edition.lower()
        if start_date:
            params["start-publish-date"] = start_date.isoformat()
        if end_date:
            params["end-publish-date"] = end_date.isoformat()

        xml_text = await self.get_text(
            "/notice/search.atom",
            params=params,
            headers={"Accept": "application/atom+xml"},
        )
        return self._parse_atom_feed(xml_text)

    def _parse_atom_feed(self, xml_content: str) -> list[GazetteNotice]:
        """Parse Atom feed XML (raises structured PARSE_ERROR on malformed XML)."""
        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError as exc:
            raise APIError(
                f"{self.source_name}: invalid Atom XML: {exc}",
                error_code=ErrorCode.PARSE_ERROR,
                source=self.source_name,
            ) from exc

        ns = {"atom": "http://www.w3.org/2005/Atom"}
        notices: list[GazetteNotice] = []
        for entry in root.findall("atom:entry", ns):
            entry_data: dict[str, Any] = {
                "id": entry.findtext("atom:id", namespaces=ns),
                "title": entry.findtext("atom:title", namespaces=ns),
                "summary": entry.findtext("atom:summary", namespaces=ns),
                "content": entry.findtext("atom:content", namespaces=ns),
                "published": entry.findtext("atom:published", namespaces=ns),
                "updated": entry.findtext("atom:updated", namespaces=ns),
                "links": [
                    {
                        "href": link.get("href"),
                        "type": link.get("type"),
                        "rel": link.get("rel"),
                    }
                    for link in entry.findall("atom:link", ns)
                ],
                "categories": [
                    {
                        "term": cat.get("term"),
                        "scheme": cat.get("scheme"),
                    }
                    for cat in entry.findall("atom:category", ns)
                ],
            }
            notices.append(self._parse_notice_from_atom(entry_data))
        return notices

    async def search_insolvency_notices(
        self,
        name: str,
        notice_type: Optional[str] = None,
    ) -> list[GazetteNotice]:
        return await self.search_notices(query=name, notice_type=notice_type or "2900")

    async def search_company_notices(
        self,
        company_name: Optional[str] = None,
        company_number: Optional[str] = None,
    ) -> list[GazetteNotice]:
        query = company_name or company_number or ""
        return await self.search_notices(query=query, notice_type="2450")

    async def get_winding_up_petitions(
        self,
        company_name: Optional[str] = None,
    ) -> list[GazetteNotice]:
        return await self.search_notices(query=company_name or "*", notice_type="2903")

    async def get_bankruptcy_orders(
        self,
        name: Optional[str] = None,
    ) -> list[GazetteNotice]:
        return await self.search_notices(query=name or "*", notice_type="2908")
