"""Contracts Finder API client.

API Documentation: https://www.contractsfinder.service.gov.uk/apidocumentation
"""

from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote

from ..models.entities import Contract
from ..primitives.parsing import as_dict, as_list, parse_datetime, parse_float
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class ContractsFinderClient(BaseAPIClient):
    """Client for the Contracts Finder API."""

    BASE_URL = "https://www.contractsfinder.service.gov.uk/api/rest/2"

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 2.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "contracts_finder"

    def _get_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
            "Content-Type": "application/json",
        }

    def _parse_contract(self, notice: dict[str, Any], releases: list[Any]) -> Contract:
        """Parse contract data from OCDS format."""
        release = as_dict(releases[0]) if releases else {}
        tender = as_dict(release.get("tender"))
        buyer = as_dict(release.get("buyer"))

        value = as_dict(tender.get("value"))
        value_low = parse_float(value.get("amount"))
        value_high = value_low

        min_val = as_dict(tender.get("minValue"))
        if min_val:
            value_low = parse_float(min_val.get("amount"), value_low)
        max_val = as_dict(tender.get("maxValue"))
        if max_val:
            value_high = parse_float(max_val.get("amount"), value_high)

        awards = [a for a in as_list(release.get("awards")) if isinstance(a, dict)]
        awarded_value: Optional[float] = None
        awarded_date: Optional[datetime] = None
        supplier_name: Optional[str] = None
        if awards:
            award = awards[0]
            awarded_value = parse_float(as_dict(award.get("value")).get("amount"))
            raw_award_date = award.get("date")
            awarded_date = parse_datetime(str(raw_award_date)) if raw_award_date else None
            suppliers = [s for s in as_list(award.get("suppliers")) if isinstance(s, dict)]
            if suppliers and suppliers[0].get("name"):
                supplier_name = str(suppliers[0]["name"])

        cpv_codes: list[str] = []
        for item in as_list(tender.get("items")):
            if not isinstance(item, dict):
                continue
            classification = as_dict(item.get("classification"))
            if classification.get("scheme") == "CPV" and classification.get("id"):
                cpv_codes.append(str(classification["id"]))

        status = tender.get("status") or notice.get("status")
        notice_id = str(notice.get("id") or release.get("ocid") or "")
        tender_period = as_dict(tender.get("tenderPeriod"))

        return Contract(
            source=self.source_name,
            notice_id=notice_id,
            title=str(tender.get("title") or notice.get("title") or "Untitled"),
            description=(
                str(tender["description"]) if tender.get("description") is not None else None
            ),
            published_date=parse_datetime(notice.get("publishedDate")),
            deadline_date=parse_datetime(
                str(tender_period["endDate"]) if tender_period.get("endDate") else None
            ),
            value_low=value_low,
            value_high=value_high,
            currency=str(value.get("currency") or "GBP"),
            buyer_name=str(buyer["name"]) if buyer.get("name") is not None else None,
            buyer_id=str(buyer["id"]) if buyer.get("id") is not None else None,
            supplier_name=supplier_name,
            awarded_date=awarded_date,
            awarded_value=awarded_value,
            status=str(status) if status is not None else None,
            cpv_codes=cpv_codes,
            region=notice.get("region"),
            notice_type=notice.get("type"),
            url=f"https://www.contractsfinder.service.gov.uk/Notice/{quote(notice_id, safe='')}",
            raw_data={"notice": notice, "release": release},
        )

    async def search(self, query: str, **kwargs: Any) -> list[Contract]:
        """Search for contracts by keyword."""
        return await self.search_contracts(query, **kwargs)

    async def search_contracts(
        self,
        query: Optional[str] = None,
        buyer_name: Optional[str] = None,
        supplier_name: Optional[str] = None,
        published_from: Optional[datetime] = None,
        published_to: Optional[datetime] = None,
        value_from: Optional[float] = None,
        value_to: Optional[float] = None,
        status: Optional[str] = None,
        cpv_codes: Optional[list[str]] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> list[Contract]:
        """Search for contracts with optional client-side refinement filters."""
        params: dict[str, Any] = {"limit": min(page_size, 100)}
        if published_from:
            params["publishedFrom"] = published_from.strftime("%Y-%m-%dT%H:%M:%SZ")
        if published_to:
            params["publishedTo"] = published_to.strftime("%Y-%m-%dT%H:%M:%SZ")
        if status:
            params["stages"] = status

        data = as_dict(await self.get("/Published/Notices/OCDS/Search", params=params))
        raw_results = as_list(data.get("results")) or as_list(data.get("releases"))

        contracts: list[Contract] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            notice = as_dict(item.get("notice")) or item
            releases = as_list(item.get("releases")) or ([item] if "ocid" in item else [])
            contract = self._parse_contract(notice, releases)

            if query and not self._matches_query(contract, query):
                continue
            if buyer_name and (
                not contract.buyer_name or buyer_name.lower() not in contract.buyer_name.lower()
            ):
                continue
            if supplier_name and (
                not contract.supplier_name
                or supplier_name.lower() not in contract.supplier_name.lower()
            ):
                continue
            if value_from is not None:
                val = contract.awarded_value or contract.value_high or contract.value_low
                if val is None or val < value_from:
                    continue
            if value_to is not None:
                val = contract.awarded_value or contract.value_low or contract.value_high
                if val is None or val > value_to:
                    continue
            if cpv_codes and not any(code in contract.cpv_codes for code in cpv_codes):
                continue

            contracts.append(contract)

        return contracts[:page_size]

    def _matches_query(self, contract: Contract, query: str) -> bool:
        """Check if contract matches search query."""
        query_lower = query.lower()
        searchable = (
            contract.title or "",
            contract.description or "",
            contract.buyer_name or "",
            contract.supplier_name or "",
        )
        return any(query_lower in field.lower() for field in searchable)

    async def search_by_buyer(
        self,
        buyer_name: str,
        page: int = 1,
        page_size: int = 20,
    ) -> list[Contract]:
        return await self.search_contracts(buyer_name=buyer_name, page=page, page_size=page_size)

    async def search_by_supplier(
        self,
        supplier_name: str,
        page: int = 1,
        page_size: int = 20,
    ) -> list[Contract]:
        return await self.search_contracts(
            supplier_name=supplier_name,
            status="Awarded",
            page=page,
            page_size=page_size,
        )

    async def search_open_tenders(
        self,
        query: Optional[str] = None,
        value_from: Optional[float] = None,
        cpv_codes: Optional[list[str]] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> list[Contract]:
        return await self.search_contracts(
            query=query,
            status="Open",
            value_from=value_from,
            cpv_codes=cpv_codes,
            page=page,
            page_size=page_size,
        )

    async def get_contract(self, notice_id: str) -> Optional[Contract]:
        """Get a specific contract by notice ID (None on 404)."""
        encoded_id = quote(notice_id, safe="")
        try:
            data = as_dict(await self.get(f"/Published/OCDS/Record/{encoded_id}"))
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        releases = as_list(data.get("releases"))
        if releases:
            return self._parse_contract({"id": notice_id}, releases)
        return None

    async def get_buyer_profile(self, buyer_name: str) -> dict[str, Any]:
        """Aggregate contract data to build a buyer profile."""
        contracts = await self.search_by_buyer(buyer_name, page_size=100)
        total_value = 0.0
        open_tenders = 0
        awarded = 0
        suppliers: set[str] = set()

        for contract in contracts:
            if contract.awarded_value:
                total_value += contract.awarded_value
            elif contract.value_high:
                total_value += contract.value_high

            if contract.status == "Open":
                open_tenders += 1
            elif contract.status == "Awarded":
                awarded += 1
                if contract.supplier_name:
                    suppliers.add(contract.supplier_name)

        return {
            "buyer_name": buyer_name,
            "total_contracts": len(contracts),
            "total_value": total_value,
            "open_tenders": open_tenders,
            "awarded_contracts": awarded,
            "unique_suppliers": len(suppliers),
            "top_suppliers": list(suppliers)[:10],
        }

    async def get_supplier_profile(self, supplier_name: str) -> dict[str, Any]:
        """Aggregate contract data to build a supplier profile."""
        contracts = await self.search_by_supplier(supplier_name, page_size=100)
        total_value = 0.0
        buyers: set[str] = set()

        for contract in contracts:
            if contract.awarded_value:
                total_value += contract.awarded_value
            elif contract.value_high:
                total_value += contract.value_high
            if contract.buyer_name:
                buyers.add(contract.buyer_name)

        return {
            "supplier_name": supplier_name,
            "awarded_contracts": len(contracts),
            "total_value": total_value,
            "unique_buyers": len(buyers),
            "top_buyers": list(buyers)[:10],
            "recent_contracts": [
                {"title": c.title, "buyer": c.buyer_name, "value": c.awarded_value}
                for c in contracts[:5]
            ],
        }
