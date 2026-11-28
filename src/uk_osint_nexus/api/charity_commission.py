"""Charity Commission API client.

API Documentation: https://api-portal.charitycommission.gov.uk/
Authentication: API key via Ocp-Apim-Subscription-Key header
"""

from datetime import date
from typing import Any, Optional
from urllib.parse import quote

from pydantic import BaseModel, Field

from ..primitives.parsing import parse_date, parse_float, parse_int
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class Trustee(BaseModel):
    """A charity trustee."""

    source: str = "charity_commission"
    charity_number: int
    charity_name: Optional[str] = None
    trustee_name: str
    trustee_id: Optional[str] = None
    is_chair: bool = False
    appointment_date: Optional[date] = None
    raw_data: Optional[dict[str, Any]] = None


class Charity(BaseModel):
    """A registered charity."""

    source: str = "charity_commission"
    charity_number: int
    charity_name: str
    charity_status: Optional[str] = None
    date_of_registration: Optional[date] = None
    date_of_removal: Optional[date] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    website: Optional[str] = None
    activities: Optional[str] = None
    classification: Optional[list[str]] = None
    income: Optional[float] = None
    spending: Optional[float] = None
    financial_year_end: Optional[date] = None
    trustees: list[Trustee] = Field(default_factory=list)
    linked_company_number: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class CharityCommissionClient(BaseAPIClient):
    """Client for the Charity Commission API."""

    BASE_URL = "https://api.charitycommission.gov.uk/register/api"

    def __init__(self, api_key: Optional[str] = None, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=api_key,
            rate_limit=kwargs.pop("rate_limit", 2.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "charity_commission"

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }
        if self.api_key:
            headers["Ocp-Apim-Subscription-Key"] = self.api_key
        return headers

    def _parse_charity(self, data: dict[str, Any]) -> Charity:
        """Parse charity data from API response."""
        address_parts = [
            str(data[key])
            for key in ("line1", "line2", "line3", "line4", "line5", "postcode")
            if data.get(key)
        ]
        raw_num = data.get("reg_charity_number") or data.get("registered_charity_number", 0)
        return Charity(
            source=self.source_name,
            charity_number=parse_int(raw_num, 0) or 0,
            charity_name=str(data.get("charity_name") or ""),
            charity_status=data.get("reg_status") or data.get("charity_registration_status"),
            date_of_registration=parse_date(data.get("date_of_registration")),
            date_of_removal=parse_date(data.get("date_of_removal")),
            address=", ".join(address_parts) if address_parts else None,
            phone=data.get("phone"),
            email=data.get("email"),
            website=data.get("web"),
            activities=data.get("activities"),
            income=parse_float(data.get("latest_income")),
            spending=parse_float(data.get("latest_expenditure")),
            linked_company_number=data.get("cio_company_number"),
            raw_data=data,
        )

    def _parse_trustee(
        self,
        data: dict[str, Any],
        charity_number: int,
        charity_name: Optional[str] = None,
    ) -> Trustee:
        """Parse trustee data from API response."""
        raw_id = data.get("trustee_id")
        return Trustee(
            source=self.source_name,
            charity_number=charity_number,
            charity_name=charity_name,
            trustee_name=str(data.get("trustee_name") or ""),
            trustee_id=str(raw_id) if raw_id is not None else None,
            is_chair=bool(data.get("trustee_is_chair", False)),
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[Charity]:
        """Search for charities by name or keyword."""
        return await self.search_charities(query, **kwargs)

    async def search_charities(
        self,
        query: str,
        search_type: str = "name",
        page: int = 0,
        page_size: int = 20,
        limit: Optional[int] = None,
    ) -> list[Charity]:
        """Search for charities by name or keyword."""
        effective_size = limit if limit is not None else page_size
        encoded_query = quote(query.strip(), safe="")
        mode = "Keyword" if search_type == "keyword" else "Name"
        endpoint = f"/allcharitydetailsV2/{mode}/{encoded_query}/{page}/{effective_size}"

        try:
            data = await self.get(endpoint)
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        charities: list[Charity] = []
        if isinstance(data, list):
            charities = [self._parse_charity(item) for item in data if isinstance(item, dict)]
        elif isinstance(data, dict) and data:
            nested = data.get("charities")
            if isinstance(nested, list):
                charities = [self._parse_charity(item) for item in nested if isinstance(item, dict)]
            else:
                charities = [self._parse_charity(data)]

        return charities[:effective_size]

    async def get_charity(self, charity_number: int) -> Optional[Charity]:
        """Get detailed charity information by registration number (None on 404)."""
        try:
            data = await self.get(
                f"/allcharitydetailsV2/RegisteredCharityNumber/{charity_number}/0"
            )
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        if not data:
            return None
        if isinstance(data, list):
            data = data[0] if data else None
        if isinstance(data, dict):
            return self._parse_charity(data)
        return None

    async def get_trustees(self, charity_number: int) -> list[Trustee]:
        """Get trustees for a charity (empty list on 404)."""
        try:
            data = await self.get(f"/TrusteeByCharityRegNo/{charity_number}")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        items: list[Any] = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("trustees"), list):
            items = data["trustees"]

        return [
            self._parse_trustee(item, charity_number)
            for item in items
            if isinstance(item, dict)
        ]

    async def get_charity_with_trustees(self, charity_number: int) -> Optional[Charity]:
        """Get charity details including trustees."""
        charity = await self.get_charity(charity_number)
        if charity:
            charity.trustees = await self.get_trustees(charity_number)
        return charity

    async def search_by_trustee_name(self, name: str) -> list[Charity]:
        """Search for charities by trustee name."""
        charities = await self.search_charities(name, search_type="keyword")
        matched: list[Charity] = []
        for charity in charities:
            trustees = await self.get_trustees(charity.charity_number)
            if any(name.lower() in trustee.trustee_name.lower() for trustee in trustees):
                charity.trustees = trustees
                matched.append(charity)
        return matched
