"""Care Quality Commission (CQC) API client.

API Documentation: https://www.cqc.org.uk/about-us/transparency/using-cqc-data
Authentication: None required
"""

import asyncio
from datetime import date
from typing import Any, Optional
from urllib.parse import quote

from pydantic import BaseModel, Field

from ..primitives.cache import SingleFlightCache
from ..primitives.parsing import as_dict, as_list, parse_date, parse_float, parse_int
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class CQCLocation(BaseModel):
    """A CQC registered care location."""

    source: str = "cqc"
    location_id: str
    name: str
    provider_id: Optional[str] = None
    provider_name: Optional[str] = None
    location_type: Optional[str] = None
    primary_inspection_category: Optional[str] = None
    specialisms: list[str] = Field(default_factory=list)
    service_types: list[str] = Field(default_factory=list)
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    town: Optional[str] = None
    county: Optional[str] = None
    region: Optional[str] = None
    postcode: Optional[str] = None
    phone_number: Optional[str] = None
    website: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    registration_status: Optional[str] = None
    registration_date: Optional[date] = None
    deregistration_date: Optional[date] = None
    overall_rating: Optional[str] = None
    report_date: Optional[date] = None
    report_link: Optional[str] = None
    safe_rating: Optional[str] = None
    effective_rating: Optional[str] = None
    caring_rating: Optional[str] = None
    responsive_rating: Optional[str] = None
    well_led_rating: Optional[str] = None
    number_of_beds: Optional[int] = None
    raw_data: Optional[dict[str, Any]] = None


class CQCProvider(BaseModel):
    """A CQC registered care provider (organisation)."""

    source: str = "cqc"
    provider_id: str
    name: str
    organisation_type: Optional[str] = None
    main_phone_number: Optional[str] = None
    website: Optional[str] = None
    postal_address_line_1: Optional[str] = None
    postal_address_line_2: Optional[str] = None
    postal_address_town: Optional[str] = None
    postal_address_county: Optional[str] = None
    postal_address_postcode: Optional[str] = None
    registration_status: Optional[str] = None
    registration_date: Optional[date] = None
    number_of_locations: int = 0
    raw_data: Optional[dict[str, Any]] = None


class CQCClient(BaseAPIClient):
    """Client for the Care Quality Commission API."""

    BASE_URL = "https://api.cqc.org.uk/public/v1"
    RATING_LEVELS: tuple[str, ...] = (
        "Outstanding",
        "Good",
        "Requires improvement",
        "Inadequate",
    )
    _DETAIL_CONCURRENCY = 5

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 4.0),
            **kwargs,
        )
        self._location_cache: SingleFlightCache[str, Optional[CQCLocation]] = SingleFlightCache(
            ttl_seconds=3600.0,
            max_entries=512,
            clock=self._clock,
        )
        self._provider_cache: SingleFlightCache[str, Optional[CQCProvider]] = SingleFlightCache(
            ttl_seconds=3600.0,
            max_entries=512,
            clock=self._clock,
        )

    @property
    def source_name(self) -> str:
        return "cqc"

    def _parse_location(self, data: dict[str, Any]) -> CQCLocation:
        """Parse location from API response (safe on null ratings)."""
        current_ratings = as_dict(data.get("currentRatings"))
        overall = as_dict(current_ratings.get("overall"))

        key_questions: dict[str, Optional[str]] = {}
        for kq in as_list(current_ratings.get("keyQuestionRatings")):
            if not isinstance(kq, dict):
                continue
            name = str(kq.get("name") or "").lower().replace(" ", "_")
            if name:
                raw_rating = kq.get("rating")
                key_questions[name] = str(raw_rating) if raw_rating is not None else None

        if not key_questions:
            for area in as_list(data.get("inspectionAreas")):
                if not isinstance(area, dict):
                    continue
                for rating in as_list(area.get("ratings")):
                    if not isinstance(rating, dict):
                        continue
                    qkey = str(rating.get("questionKey") or "").lower()
                    if qkey:
                        raw_rating = rating.get("rating")
                        key_questions[qkey] = str(raw_rating) if raw_rating is not None else None

        specialisms = [
            str(s.get("name") if isinstance(s, dict) else s)
            for s in as_list(data.get("specialisms"))
            if s
        ]
        service_types = [
            str(s["name"])
            for s in as_list(data.get("regulatedActivities"))
            if isinstance(s, dict) and s.get("name")
        ]

        overall_rating = overall.get("rating")
        report_date_raw = overall.get("reportDate")
        report_link = overall.get("reportLinkId")

        return CQCLocation(
            source=self.source_name,
            location_id=str(data.get("locationId") or ""),
            name=str(data.get("name") or ""),
            provider_id=data.get("providerId"),
            provider_name=data.get("providerName"),
            location_type=data.get("type"),
            primary_inspection_category=data.get("primaryInspectionCategoryName"),
            specialisms=specialisms,
            service_types=service_types,
            address_line_1=data.get("postalAddressLine1"),
            address_line_2=data.get("postalAddressLine2"),
            town=data.get("postalAddressTownCity"),
            county=data.get("postalAddressCounty"),
            region=data.get("region"),
            postcode=data.get("postalCode"),
            phone_number=data.get("mainPhoneNumber"),
            website=data.get("website"),
            latitude=parse_float(data.get("latitude")),
            longitude=parse_float(data.get("longitude")),
            registration_status=data.get("registrationStatus"),
            registration_date=parse_date(data.get("registrationDate")),
            deregistration_date=parse_date(data.get("deregistrationDate")),
            overall_rating=str(overall_rating) if overall_rating is not None else None,
            report_date=parse_date(str(report_date_raw)) if report_date_raw else None,
            report_link=str(report_link) if report_link is not None else None,
            safe_rating=key_questions.get("safe"),
            effective_rating=key_questions.get("effective"),
            caring_rating=key_questions.get("caring"),
            responsive_rating=key_questions.get("responsive"),
            well_led_rating=key_questions.get("well_led") or key_questions.get("well-led"),
            number_of_beds=parse_int(data.get("numberOfBeds")),
            raw_data=data,
        )

    def _parse_provider(self, data: dict[str, Any]) -> CQCProvider:
        """Parse provider from API response."""
        raw_loc_ids = data.get("locationIds")
        if isinstance(raw_loc_ids, int):
            num_locations = raw_loc_ids
        elif isinstance(raw_loc_ids, list):
            num_locations = len(raw_loc_ids)
        else:
            num_locations = 0

        return CQCProvider(
            source=self.source_name,
            provider_id=str(data.get("providerId") or ""),
            name=str(data.get("name") or ""),
            organisation_type=data.get("organisationType"),
            main_phone_number=data.get("mainPhoneNumber"),
            website=data.get("website"),
            postal_address_line_1=data.get("postalAddressLine1"),
            postal_address_line_2=data.get("postalAddressLine2"),
            postal_address_town=data.get("postalAddressTownCity"),
            postal_address_county=data.get("postalAddressCounty"),
            postal_address_postcode=data.get("postalCode"),
            registration_status=data.get("registrationStatus"),
            registration_date=parse_date(data.get("registrationDate")),
            number_of_locations=num_locations,
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[CQCLocation]:
        """Search locations by name."""
        return await self.search_locations(name=query, **kwargs)

    async def search_locations(
        self,
        name: Optional[str] = None,
        postcode: Optional[str] = None,
        overall_rating: Optional[str] = None,
        location_type: Optional[str] = None,
        page: int = 1,
        per_page: int = 20,
    ) -> list[CQCLocation]:
        """Search CQC registered locations with bounded concurrent detail enrichment."""
        params: dict[str, Any] = {
            "page": page,
            "perPage": per_page,
        }
        if name:
            params["partnerCode"] = "CQC"
            params["q"] = name
        if postcode:
            params["postalCode"] = postcode.replace(" ", "").upper()
        if overall_rating:
            params["overallRating"] = overall_rating
        if location_type:
            params["locationType"] = location_type

        data = as_dict(await self.get("/locations", params=params))
        raw_items = [item for item in as_list(data.get("locations")) if isinstance(item, dict)]

        semaphore = asyncio.Semaphore(self._DETAIL_CONCURRENCY)

        async def _enrich(item: dict[str, Any]) -> CQCLocation:
            loc_id = item.get("locationId")
            if isinstance(loc_id, str) and loc_id:
                async with semaphore:
                    try:
                        detail = await self.get_location(loc_id)
                        if detail is not None:
                            return detail
                    except APIError:
                        pass
            return self._parse_location(item)

        if not raw_items:
            return []
        return list(await asyncio.gather(*(_enrich(item) for item in raw_items)))

    async def get_location(self, location_id: str) -> Optional[CQCLocation]:
        """Get detailed information about a specific location (single-flight cached)."""
        encoded_id = quote(location_id, safe="")

        async def _load() -> Optional[CQCLocation]:
            try:
                data = as_dict(await self.get(f"/locations/{encoded_id}"))
            except APIError as exc:
                if exc.error_code == ErrorCode.NOT_FOUND:
                    return None
                raise
            return self._parse_location(data) if data else None

        return await self._location_cache.get_or_load(location_id, _load)

    async def search_providers(
        self,
        name: Optional[str] = None,
        postcode: Optional[str] = None,
        page: int = 1,
        per_page: int = 20,
    ) -> list[CQCProvider]:
        """Search CQC registered providers with bounded concurrent detail enrichment."""
        params: dict[str, Any] = {"page": page, "perPage": per_page}
        if name:
            params["q"] = name
        if postcode:
            params["postalCode"] = postcode.replace(" ", "").upper()

        data = as_dict(await self.get("/providers", params=params))
        raw_items = [item for item in as_list(data.get("providers")) if isinstance(item, dict)]
        semaphore = asyncio.Semaphore(self._DETAIL_CONCURRENCY)

        async def _enrich(item: dict[str, Any]) -> CQCProvider:
            prov_id = item.get("providerId")
            if isinstance(prov_id, str) and prov_id:
                async with semaphore:
                    try:
                        detail = await self.get_provider(prov_id)
                        if detail is not None:
                            return detail
                    except APIError:
                        pass
            return self._parse_provider(item)

        if not raw_items:
            return []
        return list(await asyncio.gather(*(_enrich(item) for item in raw_items)))

    async def get_provider(self, provider_id: str) -> Optional[CQCProvider]:
        """Get detailed information about a specific provider (single-flight cached)."""
        encoded_id = quote(provider_id, safe="")

        async def _load() -> Optional[CQCProvider]:
            try:
                data = as_dict(await self.get(f"/providers/{encoded_id}"))
            except APIError as exc:
                if exc.error_code == ErrorCode.NOT_FOUND:
                    return None
                raise
            return self._parse_provider(data) if data else None

        return await self._provider_cache.get_or_load(provider_id, _load)

    async def get_provider_locations(self, provider_id: str) -> list[CQCLocation]:
        """Get up to 20 locations for a provider with bounded concurrency."""
        encoded_id = quote(provider_id, safe="")
        data = as_dict(await self.get(f"/providers/{encoded_id}"))
        location_ids = [
            str(loc_id) for loc_id in as_list(data.get("locationIds"))[:20] if loc_id
        ]
        if not location_ids:
            return []

        semaphore = asyncio.Semaphore(self._DETAIL_CONCURRENCY)

        async def _fetch(loc_id: str) -> Optional[CQCLocation]:
            async with semaphore:
                return await self.get_location(loc_id)

        results = await asyncio.gather(*(_fetch(loc_id) for loc_id in location_ids))
        return [loc for loc in results if loc is not None]

    async def search_care_homes(
        self,
        postcode: Optional[str] = None,
        min_rating: Optional[str] = None,
    ) -> list[CQCLocation]:
        """Search for care homes with safe rating comparison."""
        locations = await self.search_locations(
            postcode=postcode,
            location_type="Social Care Org",
            per_page=50,
        )
        if min_rating and min_rating in self.RATING_LEVELS:
            min_index = self.RATING_LEVELS.index(min_rating)
            locations = [
                loc
                for loc in locations
                if loc.overall_rating in self.RATING_LEVELS
                and self.RATING_LEVELS.index(loc.overall_rating) <= min_index
            ]
        return locations

    async def search_gp_surgeries(
        self,
        postcode: Optional[str] = None,
        name: Optional[str] = None,
    ) -> list[CQCLocation]:
        return await self.search_locations(
            name=name,
            postcode=postcode,
            location_type="Primary Medical Services",
            per_page=50,
        )

    async def get_inadequate_providers(
        self,
        postcode: Optional[str] = None,
        location_type: Optional[str] = None,
    ) -> list[CQCLocation]:
        return await self.search_locations(
            postcode=postcode,
            location_type=location_type,
            overall_rating="Inadequate",
            per_page=100,
        )

    async def get_rating_summary(self, postcode: str) -> dict[str, Any]:
        locations = await self.search_locations(postcode=postcode, per_page=100)
        ratings: dict[str, int] = {}
        types: dict[str, int] = {}
        for loc in locations:
            rating = loc.overall_rating or "Not rated"
            ratings[rating] = ratings.get(rating, 0) + 1
            loc_type = loc.location_type or "Unknown"
            types[loc_type] = types.get(loc_type, 0) + 1
        return {
            "postcode": postcode,
            "total_locations": len(locations),
            "rating_distribution": ratings,
            "type_distribution": types,
        }
