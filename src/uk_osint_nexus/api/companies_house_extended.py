"""Extended Companies House API features.

Additional endpoints for:
- Disqualified Directors
- Persons with Significant Control (PSC)
- Company Charges (Mortgages/Security)
- Register of Overseas Entities
"""

from datetime import date
from typing import Any, Optional
from urllib.parse import quote

from pydantic import BaseModel, Field

from ..primitives.parsing import as_dict, as_list, normalize_company_number, parse_date
from ..primitives.resilience import ErrorCode
from .base import APIError
from .companies_house import CompaniesHouseClient


class DisqualifiedDirector(BaseModel):
    """A disqualified director record."""

    source: str = "companies_house"
    name: str
    forename: Optional[str] = None
    surname: Optional[str] = None
    date_of_birth: Optional[str] = None
    nationality: Optional[str] = None
    address: Optional[dict[str, Any]] = None
    disqualified_from: Optional[date] = None
    disqualified_until: Optional[date] = None
    reason: Optional[str] = None
    case_identifier: Optional[str] = None
    court: Optional[str] = None
    act: Optional[str] = None
    company_names: list[str] = Field(default_factory=list)
    has_exemption: bool = False
    exemption_details: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class PersonWithSignificantControl(BaseModel):
    """A Person with Significant Control (PSC) record."""

    source: str = "companies_house"
    company_number: str
    company_name: Optional[str] = None
    name: str
    name_elements: Optional[dict[str, Any]] = None
    date_of_birth: Optional[dict[str, Any]] = None
    nationality: Optional[str] = None
    country_of_residence: Optional[str] = None
    address: Optional[dict[str, Any]] = None
    natures_of_control: list[str] = Field(default_factory=list)
    notified_on: Optional[date] = None
    ceased_on: Optional[date] = None
    kind: str = "individual"
    identification: Optional[dict[str, Any]] = None
    raw_data: Optional[dict[str, Any]] = None


class CompanyCharge(BaseModel):
    """A company charge (mortgage/security) record."""

    source: str = "companies_house"
    company_number: str
    company_name: Optional[str] = None
    charge_number: Optional[str] = None
    charge_code: Optional[str] = None
    classification: Optional[dict[str, Any]] = None
    status: str
    secured_details: Optional[dict[str, Any]] = None
    particulars: Optional[str] = None
    assets_ceased_released: Optional[str] = None
    persons_entitled: list[dict[str, Any]] = Field(default_factory=list)
    created_on: Optional[date] = None
    delivered_on: Optional[date] = None
    satisfied_on: Optional[date] = None
    covering_instrument_date: Optional[date] = None
    scottish_alterations: Optional[dict[str, Any]] = None
    raw_data: Optional[dict[str, Any]] = None


class OverseasEntity(BaseModel):
    """A registered overseas entity."""

    source: str = "companies_house"
    entity_number: str
    entity_name: str
    incorporation_country: Optional[str] = None
    legal_form: Optional[str] = None
    governing_law: Optional[str] = None
    principal_address: Optional[dict[str, Any]] = None
    service_address: Optional[dict[str, Any]] = None
    beneficial_owners: list[dict[str, Any]] = Field(default_factory=list)
    registered_on: Optional[date] = None
    registration_status: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class CompaniesHouseExtendedClient(CompaniesHouseClient):
    """Extended Companies House client with additional endpoints."""

    async def search_disqualified_officers(
        self,
        query: str,
        items_per_page: int = 20,
        start_index: int = 0,
    ) -> list[DisqualifiedDirector]:
        """Search for disqualified directors."""
        params = {
            "q": query,
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        data = as_dict(await self.get("/search/disqualified-officers", params=params))
        return [
            self._parse_disqualified_director(item)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    async def get_disqualified_officer(
        self,
        officer_id: str,
    ) -> Optional[DisqualifiedDirector]:
        """Get details of a specific disqualified officer (None on 404)."""
        encoded_id = quote(officer_id, safe="")
        try:
            data = as_dict(await self.get(f"/disqualified-officers/natural/{encoded_id}"))
            return self._parse_disqualified_director(data) if data else None
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

    def _parse_disqualified_director(self, data: dict[str, Any]) -> DisqualifiedDirector:
        """Parse disqualified director from API response."""
        disqualifications = [
            d for d in as_list(data.get("disqualifications")) if isinstance(d, dict)
        ]
        first_disq = disqualifications[0] if disqualifications else {}
        reason_obj = as_dict(first_disq.get("reason"))

        company_names: list[str] = []
        for disq in disqualifications:
            for company in as_list(disq.get("company_names")):
                company_names.append(str(company))

        exemptions = as_list(data.get("exemptions"))
        full_name = (
            str(data.get("title") or "")
            or f"{data.get('forename') or ''} {data.get('surname') or ''}".strip()
        )
        raw_dob = data.get("date_of_birth")
        dob_str = str(raw_dob) if raw_dob is not None else None

        return DisqualifiedDirector(
            source="companies_house",
            name=full_name,
            forename=data.get("forename"),
            surname=data.get("surname"),
            date_of_birth=dob_str,
            nationality=data.get("nationality"),
            address=as_dict(data.get("address")) or None,
            disqualified_from=parse_date(first_disq.get("disqualified_from")),
            disqualified_until=parse_date(first_disq.get("disqualified_until")),
            reason=str(reason_obj["description_identifier"])
            if reason_obj.get("description_identifier") is not None
            else None,
            case_identifier=first_disq.get("case_identifier"),
            court=first_disq.get("court_name"),
            act=str(reason_obj["act"]) if reason_obj.get("act") is not None else None,
            company_names=company_names,
            has_exemption=len(exemptions) > 0,
            exemption_details=str(exemptions) if exemptions else None,
            raw_data=data,
        )

    async def get_company_pscs(
        self,
        company_number: str,
        items_per_page: int = 25,
        start_index: int = 0,
    ) -> list[PersonWithSignificantControl]:
        """Get PSCs for a company."""
        normalized = normalize_company_number(company_number)
        encoded = quote(normalized, safe="")
        params = {
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        try:
            data = as_dict(
                await self.get(
                    f"/company/{encoded}/persons-with-significant-control",
                    params=params,
                )
            )
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        return [
            self._parse_psc(item, normalized)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    def _parse_psc(
        self,
        data: dict[str, Any],
        company_number: str,
    ) -> PersonWithSignificantControl:
        """Parse PSC from API response."""
        return PersonWithSignificantControl(
            source="companies_house",
            company_number=company_number,
            name=str(data.get("name") or ""),
            name_elements=as_dict(data.get("name_elements")) or None,
            date_of_birth=as_dict(data.get("date_of_birth")) or None,
            nationality=data.get("nationality"),
            country_of_residence=data.get("country_of_residence"),
            address=as_dict(data.get("address")) or None,
            natures_of_control=[str(n) for n in as_list(data.get("natures_of_control"))],
            notified_on=parse_date(data.get("notified_on")),
            ceased_on=parse_date(data.get("ceased_on")),
            kind=str(data.get("kind") or "individual"),
            identification=as_dict(data.get("identification")) or None,
            raw_data=data,
        )

    async def get_company_charges(
        self,
        company_number: str,
        items_per_page: int = 25,
        start_index: int = 0,
    ) -> list[CompanyCharge]:
        """Get charges (mortgages/security) for a company."""
        normalized = normalize_company_number(company_number)
        encoded = quote(normalized, safe="")
        params = {
            "items_per_page": items_per_page,
            "start_index": start_index,
        }
        try:
            data = as_dict(await self.get(f"/company/{encoded}/charges", params=params))
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        return [
            self._parse_charge(item, normalized)
            for item in as_list(data.get("items"))
            if isinstance(item, dict)
        ]

    def _parse_charge(self, data: dict[str, Any], company_number: str) -> CompanyCharge:
        """Parse charge from API response."""
        particulars_obj = as_dict(data.get("particulars"))
        raw_desc = particulars_obj.get("description")
        return CompanyCharge(
            source="companies_house",
            company_number=company_number,
            charge_number=str(data["charge_number"])
            if data.get("charge_number") is not None
            else None,
            charge_code=data.get("charge_code"),
            classification=as_dict(data.get("classification")) or None,
            status=str(data.get("status") or "unknown"),
            secured_details=as_dict(data.get("secured_details")) or None,
            particulars=str(raw_desc) if raw_desc is not None else None,
            assets_ceased_released=data.get("assets_ceased_released"),
            persons_entitled=[
                p for p in as_list(data.get("persons_entitled")) if isinstance(p, dict)
            ],
            created_on=parse_date(data.get("created_on")),
            delivered_on=parse_date(data.get("delivered_on")),
            satisfied_on=parse_date(data.get("satisfied_on")),
            covering_instrument_date=parse_date(data.get("covering_instrument_date")),
            scottish_alterations=as_dict(data.get("scottish_alterations")) or None,
            raw_data=data,
        )

    async def get_overseas_entity(self, oe_number: str) -> Optional[OverseasEntity]:
        """Get an overseas entity by number (None if not found or not an overseas entity)."""
        normalized = normalize_company_number(oe_number)
        encoded = quote(normalized, safe="")
        try:
            data = as_dict(await self.get(f"/company/{encoded}"))
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        if data.get("type") != "registered-overseas-entity":
            return None

        foreign_details = as_dict(data.get("foreign_company_details"))
        originating_reg = as_dict(foreign_details.get("originating_registry"))
        country = originating_reg.get("country")
        legal_form = foreign_details.get("legal_form")
        governed_by = foreign_details.get("governed_by")

        created_raw = data.get("date_of_creation")
        status_raw = data.get("company_status")
        return OverseasEntity(
            source="companies_house",
            entity_number=oe_number,
            entity_name=str(data.get("company_name") or ""),
            incorporation_country=str(country) if country is not None else None,
            legal_form=str(legal_form) if legal_form is not None else None,
            governing_law=str(governed_by) if governed_by is not None else None,
            principal_address=as_dict(data.get("registered_office_address")) or None,
            service_address=as_dict(data.get("service_address")) or None,
            registered_on=parse_date(str(created_raw)) if created_raw is not None else None,
            registration_status=str(status_raw) if status_raw is not None else None,
            raw_data=data,
        )

    async def search_overseas_entities(
        self,
        query: str,
        items_per_page: int = 20,
    ) -> list[OverseasEntity]:
        """Search for overseas entities."""
        companies = await self.search_companies(query, items_per_page=items_per_page)
        entities: list[OverseasEntity] = []
        for company in companies:
            if company.company_number.startswith("OE"):
                entity = await self.get_overseas_entity(company.company_number)
                if entity:
                    entities.append(entity)
        return entities
