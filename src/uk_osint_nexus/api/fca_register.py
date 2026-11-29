"""FCA Financial Services Register API client.

API Documentation: https://register.fca.org.uk/s/resources
Rate Limit: 50 requests per 10 seconds
Authentication: API key via X-Auth-Key header + email via X-Auth-Email
"""

from datetime import date
from typing import Any, Optional
from urllib.parse import quote

from pydantic import BaseModel, Field

from ..primitives.parsing import parse_date
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class FCAIndividual(BaseModel):
    """An individual registered with the FCA."""

    source: str = "fca_register"
    individual_reference_number: str
    name: str
    status: Optional[str] = None
    firm_reference_number: Optional[str] = None
    firm_name: Optional[str] = None
    functions: list[str] = Field(default_factory=list)
    raw_data: Optional[dict[str, Any]] = None


class FCAFirm(BaseModel):
    """A firm registered with the FCA."""

    source: str = "fca_register"
    firm_reference_number: str
    firm_name: str
    status: Optional[str] = None
    status_effective_date: Optional[date] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    website: Optional[str] = None
    firm_type: Optional[str] = None
    business_types: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    individuals: list[FCAIndividual] = Field(default_factory=list)
    appointed_representatives: list[str] = Field(default_factory=list)
    has_disciplinary_history: bool = False
    disciplinary_actions: list[dict[str, Any]] = Field(default_factory=list)
    company_number: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class FCARegisterClient(BaseAPIClient):
    """Client for the FCA Financial Services Register API."""

    BASE_URL = "https://register.fca.org.uk/services/V0.1"

    def __init__(
        self,
        api_key: Optional[str] = None,
        email: Optional[str] = None,
        **kwargs: Any,
    ):
        self.email = email
        super().__init__(
            base_url=self.BASE_URL,
            api_key=api_key,
            rate_limit=kwargs.pop("rate_limit", 5.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "fca_register"

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }
        if self.api_key:
            headers["X-Auth-Key"] = self.api_key
        if self.email:
            headers["X-Auth-Email"] = self.email
        return headers

    def _parse_firm(self, data: dict[str, Any]) -> FCAFirm:
        """Parse firm data from API response."""
        address_parts = [
            str(data[key])
            for key in (
                "Address Line 1",
                "Address Line 2",
                "Address Line 3",
                "Address Line 4",
                "Town",
                "Postcode",
            )
            if data.get(key)
        ]
        address = ", ".join(address_parts) if address_parts else data.get("Address")
        return FCAFirm(
            source=self.source_name,
            firm_reference_number=str(
                data.get("FRN") or data.get("Firm Reference Number") or ""
            ),
            firm_name=str(data.get("Organisation Name") or data.get("Firm Name") or ""),
            status=data.get("Status"),
            status_effective_date=parse_date(data.get("Status Effective Date")),
            address=address,
            phone=data.get("Phone"),
            email=data.get("Email Address"),
            website=data.get("Website Address"),
            firm_type=data.get("Firm Type"),
            company_number=data.get("Companies House Number"),
            raw_data=data,
        )

    def _parse_individual(self, data: dict[str, Any]) -> FCAIndividual:
        """Parse individual data from API response."""
        frn = data.get("FRN")
        return FCAIndividual(
            source=self.source_name,
            individual_reference_number=str(
                data.get("IRN") or data.get("Individual Reference Number") or ""
            ),
            name=str(data.get("Name") or data.get("Full Name") or ""),
            status=data.get("Status"),
            firm_reference_number=str(frn) if frn is not None else "",
            firm_name=data.get("Firm Name"),
            raw_data=data,
        )

    @staticmethod
    def _extract_data_list(payload: Any) -> list[Any]:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            nested = payload.get("Data")
            if isinstance(nested, list):
                return nested
        return []

    async def search(self, query: str, **kwargs: Any) -> list[FCAFirm]:
        """Search for firms by name."""
        return await self.search_firms(query, **kwargs)

    async def search_firms(
        self,
        query: str,
        limit: Optional[int] = None,
    ) -> list[FCAFirm]:
        """Search for firms by name."""
        try:
            data = await self.get("/Search", params={"q": query, "type": "firm"})
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        firms = [
            self._parse_firm(item)
            for item in self._extract_data_list(data)
            if isinstance(item, dict)
        ]
        return firms[:limit] if limit is not None else firms

    async def search_individuals(
        self,
        query: str,
        limit: Optional[int] = None,
    ) -> list[FCAIndividual]:
        """Search for individuals by name."""
        try:
            data = await self.get("/Search", params={"q": query, "type": "individual"})
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        individuals = [
            self._parse_individual(item)
            for item in self._extract_data_list(data)
            if isinstance(item, dict)
        ]
        return individuals[:limit] if limit is not None else individuals

    async def get_firm(self, frn: str) -> Optional[FCAFirm]:
        """Get detailed firm information by FRN (None on 404)."""
        encoded_frn = quote(frn, safe="")
        try:
            data = await self.get(f"/Firm/{encoded_frn}")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        if not data:
            return None
        if isinstance(data, dict) and "Data" in data:
            nested = data["Data"]
            data = nested[0] if isinstance(nested, list) and nested else nested
        return self._parse_firm(data) if isinstance(data, dict) else None

    async def get_firm_individuals(self, frn: str) -> list[FCAIndividual]:
        """Get individuals at a firm."""
        encoded_frn = quote(frn, safe="")
        try:
            data = await self.get(f"/Firm/{encoded_frn}/Individuals")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        individuals: list[FCAIndividual] = []
        for item in self._extract_data_list(data):
            if isinstance(item, dict):
                ind = self._parse_individual(item)
                ind.firm_reference_number = frn
                individuals.append(ind)
        return individuals

    async def get_firm_permissions(self, frn: str) -> list[str]:
        """Get regulated permissions for a firm."""
        encoded_frn = quote(frn, safe="")
        try:
            data = await self.get(f"/Firm/{encoded_frn}/Permissions")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        permissions: list[str] = []
        for item in self._extract_data_list(data):
            if isinstance(item, dict):
                perm = item.get("Permission") or item.get("Regulated Activity")
                if perm:
                    permissions.append(str(perm))
            elif isinstance(item, str):
                permissions.append(item)
        return permissions

    async def get_firm_disciplinary_history(self, frn: str) -> list[dict[str, Any]]:
        """Get disciplinary history for a firm."""
        encoded_frn = quote(frn, safe="")
        try:
            data = await self.get(f"/Firm/{encoded_frn}/DisciplinaryHistory")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        return [item for item in self._extract_data_list(data) if isinstance(item, dict)]

    async def get_firm_full(self, frn: str) -> Optional[FCAFirm]:
        """Get complete firm information including individuals and permissions."""
        firm = await self.get_firm(frn)
        if firm:
            firm.individuals = await self.get_firm_individuals(frn)
            firm.permissions = await self.get_firm_permissions(frn)
            disciplinary = await self.get_firm_disciplinary_history(frn)
            firm.disciplinary_actions = disciplinary
            firm.has_disciplinary_history = len(disciplinary) > 0
        return firm

    async def get_individual(self, irn: str) -> Optional[FCAIndividual]:
        """Get individual details by IRN (None on 404)."""
        encoded_irn = quote(irn, safe="")
        try:
            data = await self.get(f"/Individuals/{encoded_irn}")
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        if not data:
            return None
        if isinstance(data, dict) and "Data" in data:
            nested = data["Data"]
            data = nested[0] if isinstance(nested, list) and nested else nested
        return self._parse_individual(data) if isinstance(data, dict) else None
