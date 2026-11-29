"""Companies House API client.

API Documentation: https://developer.company-information.service.gov.uk/
Rate Limit: 600 requests per 5 minutes (2/second average)
Authentication: API key via HTTP Basic Auth (key as username, no password)
"""

import base64
from typing import Any, Optional
from urllib.parse import quote

from ..models.entities import Address, Company, Officer
from ..primitives.parsing import as_dict, as_list, normalize_company_number, parse_date
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


def _extract_officer_id(data: dict[str, Any]) -> Optional[str]:
    """Safely extract officer_id from Companies House ``links`` payload."""
    links = as_dict(data.get("links"))
    officer_links = as_dict(links.get("officer"))
    appointments = officer_links.get("appointments")
    if not isinstance(appointments, str) or not appointments:
        return None
    parts = [part for part in appointments.split("/") if part]
    if len(parts) >= 2:
        return parts[-2]
    return None


class CompaniesHouseClient(BaseAPIClient):
    """Client for the Companies House API."""

    BASE_URL = "https://api.company-information.service.gov.uk"

    def __init__(self, api_key: Optional[str] = None, **kwargs: Any):
        encoded_key = base64.b64encode(f"{api_key}:".encode()).decode() if api_key else None
        super().__init__(
            base_url=self.BASE_URL,
            api_key=encoded_key,
            rate_limit=kwargs.pop("rate_limit", 2.0),
            **kwargs,
        )
        self._raw_api_key = api_key

    @property
    def source_name(self) -> str:
        return "companies_house"

    def _parse_address(self, addr_data: dict[str, Any]) -> Address:
        """Parse Companies House address format."""
        return Address(
            address_line_1=addr_data.get("address_line_1"),
            address_line_2=addr_data.get("address_line_2"),
            locality=addr_data.get("locality"),
            region=addr_data.get("region"),
            postal_code=addr_data.get("postal_code"),
            country=addr_data.get("country") or "United Kingdom",
        )

    def _parse_company(self, data: dict[str, Any]) -> Company:
        """Parse company data from API response."""
        reg_addr = as_dict(data.get("registered_office_address"))
        search_addr = as_dict(data.get("address"))
        address: Optional[Address] = None
        if reg_addr:
            address = self._parse_address(reg_addr)
        elif search_addr:
            address = self._parse_address(search_addr)

        previous_names = [
            {
                "name": pn.get("name"),
                "effective_from": pn.get("effective_from"),
                "ceased_on": pn.get("ceased_on"),
            }
            for pn in as_list(data.get("previous_company_names"))
            if isinstance(pn, dict)
        ]

        return Company(
            source=self.source_name,
            company_number=str(data.get("company_number") or ""),
            company_name=str(data.get("company_name") or data.get("title") or ""),
            company_status=data.get("company_status"),
            company_type=data.get("company_type") or data.get("type"),
            date_of_creation=parse_date(data.get("date_of_creation")),
            date_of_cessation=parse_date(data.get("date_of_cessation")),
            registered_office_address=address,
            sic_codes=[str(c) for c in as_list(data.get("sic_codes"))],
            previous_names=previous_names,
            has_charges=bool(data.get("has_charges", False)),
            has_insolvency_history=bool(data.get("has_insolvency_history", False)),
            raw_data=data,
        )

    def _parse_officer(
        self,
        data: dict[str, Any],
        company_number: Optional[str] = None,
    ) -> Officer:
        """Parse officer data from API response."""
        addr_dict = as_dict(data.get("address"))
        address = self._parse_address(addr_dict) if addr_dict else None
        dob = data.get("date_of_birth") if isinstance(data.get("date_of_birth"), dict) else None

        comp_num = company_number
        comp_name: Optional[str] = None
        appointed_to = as_dict(data.get("appointed_to"))
        if appointed_to:
            comp_num = str(appointed_to.get("company_number") or company_number or "") or None
            raw_name = appointed_to.get("company_name")
            comp_name = str(raw_name) if raw_name is not None else None

        return Officer(
            source=self.source_name,
            officer_id=_extract_officer_id(data),
            name=str(data.get("name") or data.get("title") or ""),
            role=str(data.get("officer_role") or "unknown"),
            appointed_on=parse_date(data.get("appointed_on")),
            resigned_on=parse_date(data.get("resigned_on")),
            date_of_birth=dob,
            nationality=data.get("nationality"),
            country_of_residence=data.get("country_of_residence"),
            occupation=data.get("occupation"),
            address=address,
            company_number=comp_num,
            company_name=comp_name,
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[Company]:
        """Search for companies by name."""
        return await self.search_companies(query, **kwargs)

    async def search_companies(
        self,
        query: str,
        items_per_page: int = 20,
        start_index: int = 0,
    ) -> list[Company]:
        """Search for companies by name."""
        params = {
            "q": query,
            "items_per_page": min(items_per_page, 100),
            "start_index": start_index,
        }
        data = as_dict(await self.get("/search/companies", params=params))
        return [
            self._parse_company(item)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    async def search_officers(
        self,
        query: str,
        items_per_page: int = 20,
        start_index: int = 0,
    ) -> list[Officer]:
        """Search for officers/directors by name."""
        params = {
            "q": query,
            "items_per_page": min(items_per_page, 100),
            "start_index": start_index,
        }
        data = as_dict(await self.get("/search/officers", params=params))
        return [
            self._parse_officer(item)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    async def get_company(self, company_number: str) -> Company:
        """Get detailed company profile by company number."""
        normalized = normalize_company_number(company_number)
        encoded = quote(normalized, safe="")
        data = as_dict(await self.get(f"/company/{encoded}"))
        return self._parse_company(data)

    async def get_company_officers(
        self,
        company_number: str,
        items_per_page: int = 50,
        start_index: int = 0,
        register_type: Optional[str] = None,
    ) -> list[Officer]:
        """Get officers for a company."""
        normalized = normalize_company_number(company_number)
        encoded = quote(normalized, safe="")
        params: dict[str, Any] = {
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        if register_type:
            params["register_type"] = register_type

        data = as_dict(await self.get(f"/company/{encoded}/officers", params=params))
        return [
            self._parse_officer(item, company_number=normalized)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    async def get_officer_appointments(
        self,
        officer_id: str,
        items_per_page: int = 50,
        start_index: int = 0,
    ) -> list[Officer]:
        """Get all company appointments for an officer."""
        encoded_id = quote(officer_id, safe="")
        params = {
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        data = as_dict(await self.get(f"/officers/{encoded_id}/appointments", params=params))
        return [
            self._parse_officer(item)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    async def get_company_filing_history(
        self,
        company_number: str,
        items_per_page: int = 25,
        start_index: int = 0,
        category: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Get filing history for a company."""
        normalized = normalize_company_number(company_number)
        encoded = quote(normalized, safe="")
        params: dict[str, Any] = {
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        if category:
            params["category"] = category

        data = as_dict(await self.get(f"/company/{encoded}/filing-history", params=params))
        return [item for item in as_list(data.get("items")) if isinstance(item, dict)]

    async def get_company_with_officers(self, company_number: str) -> Company:
        """Get company profile with all officers populated."""
        company = await self.get_company(company_number)
        company.officers = await self.get_company_officers(company_number)
        return company

    async def get_disqualified_officer(self, officer_id: str) -> Optional[Any]:
        """Check if an officer is disqualified (returns None on 404)."""
        encoded_id = quote(officer_id, safe="")
        try:
            data = await self.get(f"/disqualified-officers/natural/{encoded_id}")
            return as_dict(data) or None
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise
