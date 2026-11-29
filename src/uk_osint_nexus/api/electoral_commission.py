"""Electoral Commission Political Finance API client.

Search Portal: https://search.electoralcommission.org.uk/
Authentication: None required for public data
"""

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel

from ..primitives.parsing import parse_date, parse_float
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class PoliticalDonation(BaseModel):
    """A political donation record."""

    source: str = "electoral_commission"
    ec_reference: Optional[str] = None
    recipient_name: str
    recipient_type: Optional[str] = None
    recipient_regulated_entity_type: Optional[str] = None
    donor_name: str
    donor_status: Optional[str] = None
    donor_company_registration: Optional[str] = None
    amount: float
    donation_type: Optional[str] = None
    nature_of_donation: Optional[str] = None
    purpose_of_visit: Optional[str] = None
    received_date: Optional[date] = None
    accepted_date: Optional[date] = None
    reported_date: Optional[date] = None
    reporting_period: Optional[str] = None
    electoral_register: Optional[str] = None
    is_aggregated: bool = False
    is_sponsorship: bool = False
    raw_data: Optional[dict[str, Any]] = None


class ElectoralCommissionClient(BaseAPIClient):
    """Client for the Electoral Commission Political Finance data."""

    BASE_URL = "https://search.electoralcommission.org.uk"

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "electoral_commission"

    def _parse_donation(self, data: dict[str, Any]) -> PoliticalDonation:
        """Parse donation data from API response."""
        raw_amount = data.get("Value") if data.get("Value") is not None else data.get("value", 0)
        return PoliticalDonation(
            source=self.source_name,
            ec_reference=data.get("ECRef") or data.get("ecReference"),
            recipient_name=str(
                data.get("RegulatedEntityName") or data.get("regulatedEntityName") or ""
            ),
            recipient_type=data.get("RegulatedEntityType") or data.get("regulatedEntityType"),
            donor_name=str(data.get("DonorName") or data.get("donorName") or ""),
            donor_status=data.get("DonorStatus") or data.get("donorStatus"),
            donor_company_registration=data.get("CompanyRegistrationNumber"),
            amount=parse_float(raw_amount, 0.0) or 0.0,
            donation_type=data.get("DonationType") or data.get("donationType"),
            nature_of_donation=data.get("NatureOfDonation") or data.get("natureOfDonation"),
            received_date=parse_date(data.get("ReceivedDate") or data.get("receivedDate")),
            accepted_date=parse_date(data.get("AcceptedDate") or data.get("acceptedDate")),
            reported_date=parse_date(data.get("ReportedDate") or data.get("reportedDate")),
            reporting_period=data.get("ReportingPeriodName") or data.get("reportingPeriodName"),
            electoral_register=data.get("RegisterName") or data.get("registerName"),
            is_aggregated=bool(data.get("IsAggregation", False)),
            is_sponsorship=bool(data.get("IsSponsorship", False)),
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[PoliticalDonation]:
        """Search for donations by donor or recipient name."""
        return await self.search_donations(query, **kwargs)

    async def search_donations(
        self,
        query: str,
        start: int = 0,
        rows: int = 50,
        sort: str = "AcceptedDate",
        order: str = "desc",
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> list[PoliticalDonation]:
        """Search for political donations."""
        params: dict[str, Any] = {
            "query": query,
            "start": start,
            "rows": rows,
            "sort": sort,
            "order": order,
            "et": ["pp", "ppm", "tp", "perpar", "rd"],
            "register": ["gb", "ni"],
            "prePoll": "false",
            "postPoll": "true",
        }
        if from_date:
            params["from"] = from_date.isoformat()
        if to_date:
            params["to"] = to_date.isoformat()

        try:
            data = await self.get("/api/search/Donations", params=params)
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        items: list[Any] = []
        if isinstance(data, dict):
            raw = data.get("Result") or data.get("results") or data.get("data") or []
            if isinstance(raw, list):
                items = raw
        elif isinstance(data, list):
            items = data

        return [self._parse_donation(item) for item in items if isinstance(item, dict)]

    async def get_donations_by_donor(
        self,
        donor_name: str,
        limit: int = 100,
    ) -> list[PoliticalDonation]:
        return await self.search_donations(donor_name, rows=limit)

    async def get_donations_to_party(
        self,
        party_name: str,
        limit: int = 100,
    ) -> list[PoliticalDonation]:
        donations = await self.search_donations(party_name, rows=limit)
        return [d for d in donations if party_name.lower() in d.recipient_name.lower()]

    async def get_donations_by_company(
        self,
        company_name: str,
        company_number: Optional[str] = None,
    ) -> list[PoliticalDonation]:
        donations = await self.search_donations(company_name)
        if company_number:
            return [d for d in donations if d.donor_company_registration == company_number]
        return [
            d for d in donations if d.donor_status in ("Company", "Limited Liability Partnership")
        ]

    async def get_top_donors(
        self,
        party_name: Optional[str] = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        query = party_name or "*"
        donations = await self.search_donations(query, rows=500, sort="Value", order="desc")
        donor_totals: dict[str, float] = {}
        for donation in donations:
            if donation.donor_name:
                donor_totals[donation.donor_name] = (
                    donor_totals.get(donation.donor_name, 0.0) + donation.amount
                )
        sorted_donors = sorted(donor_totals.items(), key=lambda x: x[1], reverse=True)
        return [
            {"donor_name": name, "total_amount": amount}
            for name, amount in sorted_donors[:limit]
        ]
