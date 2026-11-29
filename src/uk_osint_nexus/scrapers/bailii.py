"""BAILII (British and Irish Legal Information Institute) scraper.

Inherits from BaseAPIClient for unified rate limiting, retries, timeouts, and circuit breaking.
"""

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..api.base import APIError, BaseAPIClient
from ..models.entities import LegalCase
from ..primitives.parsing import parse_date
from ..primitives.resilience import ErrorCode


class BAILIIScraper(BaseAPIClient):
    """Scraper for BAILII legal database."""

    BASE_URL = "https://www.bailii.org"
    SEARCH_PATH = "/cgi-bin/lucy_search_1.cgi"

    COURTS: dict[str, str] = {
        "uksc": "UK Supreme Court",
        "ukhl": "UK House of Lords",
        "ewca": "England and Wales Court of Appeal",
        "ewhc": "England and Wales High Court",
        "ewcop": "England and Wales Court of Protection",
        "ukut": "UK Upper Tribunal",
        "ukftt": "UK First-tier Tribunal",
        "scot": "Scottish Courts",
        "nica": "Northern Ireland Court of Appeal",
        "nie": "Employment Tribunals (NI)",
    }

    def __init__(self, rate_limit: float = 1.0, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=rate_limit,
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "bailii"

    def _get_headers(self) -> dict[str, str]:
        return {
            "User-Agent": "UK-OSINT-Nexus/0.1.0 (Research Tool)",
            "Accept": "text/html,application/xhtml+xml",
        }

    def _parse_date(self, date_str: Optional[str]) -> Optional[date]:
        """Parse BAILII dates, preferring full dates before citation year fallback."""
        return parse_date(date_str, allow_year_fallback=True)

    def _parse_neutral_citation(self, text: str) -> Optional[str]:
        """Extract neutral citation from text (e.g., ``[2024] UKSC 1``)."""
        pattern = (
            r"\[\d{4}\]\s+[A-Z]+\s+"
            r"(?:Civ|Crim|Ch|QB|KB|Fam|Admin|Pat|Costs|TCC|IPEC|Comm)?\s*\d+"
        )
        match = re.search(pattern, text)
        return match.group(0) if match else None

    def _parse_case_name(self, title: str) -> str:
        """Clean up case name from search results."""
        cleaned = re.sub(r"^\[\d{4}\]\s+[A-Z]+\s+\d+\s*[-:]\s*", "", title)
        cleaned = re.sub(r"^(Re|In the matter of)\s+", "", cleaned, flags=re.IGNORECASE)
        return cleaned.strip()

    def _extract_court(self, url: str, text: str) -> Optional[str]:
        """Extract court name from URL or citation text."""
        url_lower = url.lower()
        for code, name in self.COURTS.items():
            if code in url_lower:
                return name

        citation_courts = {
            "UKSC": "UK Supreme Court",
            "UKHL": "UK House of Lords",
            "EWCA Civ": "Court of Appeal (Civil Division)",
            "EWCA Crim": "Court of Appeal (Criminal Division)",
            "EWHC": "High Court",
            "UKUT": "Upper Tribunal",
            "UKFTT": "First-tier Tribunal",
        }
        for code, name in citation_courts.items():
            if code in text:
                return name
        return None

    async def search(
        self,
        query: str,
        court: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        max_results: int = 20,
        **kwargs: Any,
    ) -> list[LegalCase]:
        """Search BAILII for legal cases."""
        params: dict[str, Any] = {
            "query": query,
            "mask_path": "",
            "show": str(max_results),
            "sort": "rank",
        }
        if court and court.lower() in self.COURTS:
            params["mask_path"] = f"/{court.lower()}/"

        html = await self.get_text(self.SEARCH_PATH, params=params)
        cases = self._parse_search_results(html)

        if date_from is not None:
            cases = [
                c for c in cases if c.date_judgment is not None and c.date_judgment >= date_from
            ]
        if date_to is not None:
            cases = [
                c for c in cases if c.date_judgment is not None and c.date_judgment <= date_to
            ]

        return cases[:max_results]

    def _parse_search_results(self, html: str) -> list[LegalCase]:
        """Parse BAILII search results HTML (pure)."""
        soup = BeautifulSoup(html, "html.parser")
        cases: list[LegalCase] = []
        seen_urls: set[str] = set()

        for link in soup.find_all("a", href=True):
            href = str(link.get("href") or "")
            if not re.search(r"/\d{4}/", href):
                continue
            if not any(court in href.lower() for court in ("uk", "ew", "scot", "ni")):
                continue

            title_text = link.get_text(strip=True)
            if not title_text or len(title_text) < 5:
                continue
            if title_text.lower() in ("next", "previous", "home", "search"):
                continue

            full_url = urljoin(self.BASE_URL, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            neutral_citation = self._parse_neutral_citation(title_text)
            case_name = self._parse_case_name(title_text)
            court = self._extract_court(href, title_text)

            parent_text = link.parent.get_text() if link.parent else ""
            case_date = self._parse_date(parent_text) or self._parse_date(neutral_citation)

            cases.append(
                LegalCase(
                    source=self.source_name,
                    case_id=href,
                    neutral_citation=neutral_citation,
                    case_name=case_name or title_text,
                    court=court,
                    date_judgment=case_date,
                    full_text_url=full_url,
                    raw_data={"title": title_text, "url": full_url},
                )
            )
        return cases

    async def get_case(self, url: str) -> Optional[LegalCase]:
        """Get detailed case information from a BAILII case URL (None on 404)."""
        try:
            html = await self.get_text(url)
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise
        return self._parse_case_page(html, url)

    def _parse_case_page(self, html: str, url: str) -> LegalCase:
        """Parse a full BAILII case page (pure)."""
        soup = BeautifulSoup(html, "html.parser")
        title_tag = soup.find("title")
        title = title_tag.get_text(strip=True) if title_tag else "Unknown Case"
        title = re.sub(r"\s*-?\s*BAILII$", "", title)

        neutral_citation = self._parse_neutral_citation(title)
        case_name = self._parse_case_name(title)
        text = soup.get_text()

        judges: list[str] = []
        before_match = re.search(
            r"Before[:\s]+([A-Z][^.]+?)(?:\n|$|Hearing)",
            text,
            re.IGNORECASE,
        )
        if before_match:
            for judge in re.split(r",|\band\b", before_match.group(1)):
                cleaned = judge.strip()
                if len(cleaned) > 3:
                    judges.append(cleaned)

        parties: list[str] = []
        v_match = re.search(r"([A-Z][^v]+)\s+v\.?\s+([A-Z][^\[]+)", title)
        if v_match:
            parties = [v_match.group(1).strip(), v_match.group(2).strip()]

        summary: Optional[str] = None
        for p in soup.find_all("p"):
            p_text = p.get_text(strip=True)
            if len(p_text) > 100 and not p_text.startswith(("BAILII", "Neutral Citation")):
                summary = p_text[:500] + "..." if len(p_text) > 500 else p_text
                break

        return LegalCase(
            source=self.source_name,
            case_id=url,
            neutral_citation=neutral_citation,
            case_name=case_name,
            court=self._extract_court(url, title),
            date_judgment=self._parse_date(text),
            judges=judges,
            parties=parties,
            summary=summary,
            full_text_url=url,
            raw_data={"title": title, "url": url},
        )

    async def search_by_party(self, party_name: str, max_results: int = 20) -> list[LegalCase]:
        """Search for cases involving a specific party."""
        return await self.search(f'"{party_name}"', max_results=max_results)

    async def search_recent(
        self,
        court: Optional[str] = None,
        days: int = 30,
        max_results: int = 20,
    ) -> list[LegalCase]:
        """Search for recent cases within the last ``days``."""
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=days)
        return await self.search(
            "*",
            court=court,
            date_from=cutoff,
            max_results=max_results,
        )
