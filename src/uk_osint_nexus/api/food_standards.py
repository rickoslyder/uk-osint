"""Food Standards Agency (FSA) Food Hygiene Rating API client.

API Documentation: https://api.ratings.food.gov.uk/help
Authentication: None required (requires x-api-version: 2 header)
"""

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel

from ..primitives.parsing import as_dict, as_list, parse_date, parse_float, parse_int
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class FoodEstablishment(BaseModel):
    """A food business establishment with hygiene rating."""

    source: str = "food_standards"
    fhrs_id: Optional[int] = None
    local_authority_business_id: Optional[str] = None
    business_name: str
    business_type: Optional[str] = None
    business_type_id: Optional[int] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    address_line_3: Optional[str] = None
    address_line_4: Optional[str] = None
    postcode: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    rating_value: Optional[str] = None
    rating_key: Optional[str] = None
    rating_date: Optional[date] = None
    new_rating_pending: bool = False
    hygiene_score: Optional[int] = None
    structural_score: Optional[int] = None
    confidence_in_management_score: Optional[int] = None
    local_authority_code: Optional[int] = None
    local_authority_name: Optional[str] = None
    local_authority_email: Optional[str] = None
    scheme_type: Optional[str] = None
    right_to_reply: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class FoodStandardsClient(BaseAPIClient):
    """Client for the Food Standards Agency Food Hygiene Rating API."""

    BASE_URL = "https://api.ratings.food.gov.uk"

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "food_standards"

    def _get_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
            "x-api-version": "2",
        }

    def _parse_establishment(self, data: dict[str, Any]) -> FoodEstablishment:
        """Parse establishment from API response (safe on null scores/geocode)."""
        scores = as_dict(data.get("scores"))
        geocode = as_dict(data.get("geocode"))
        raw_rating = data.get("RatingValue")

        return FoodEstablishment(
            source=self.source_name,
            fhrs_id=parse_int(data.get("FHRSID")),
            local_authority_business_id=data.get("LocalAuthorityBusinessID"),
            business_name=str(data.get("BusinessName") or ""),
            business_type=data.get("BusinessType"),
            business_type_id=parse_int(data.get("BusinessTypeID")),
            address_line_1=data.get("AddressLine1"),
            address_line_2=data.get("AddressLine2"),
            address_line_3=data.get("AddressLine3"),
            address_line_4=data.get("AddressLine4"),
            postcode=data.get("PostCode"),
            latitude=parse_float(geocode.get("latitude")),
            longitude=parse_float(geocode.get("longitude")),
            rating_value=str(raw_rating) if raw_rating is not None else None,
            rating_key=data.get("RatingKey"),
            rating_date=parse_date(data.get("RatingDate")),
            new_rating_pending=bool(data.get("NewRatingPending", False)),
            hygiene_score=parse_int(scores.get("Hygiene")),
            structural_score=parse_int(scores.get("Structural")),
            confidence_in_management_score=parse_int(scores.get("ConfidenceInManagement")),
            local_authority_code=parse_int(data.get("LocalAuthorityCode")),
            local_authority_name=data.get("LocalAuthorityName"),
            local_authority_email=data.get("LocalAuthorityEmailAddress"),
            scheme_type=data.get("SchemeType"),
            right_to_reply=data.get("RightToReply"),
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[FoodEstablishment]:
        """Search establishments by name."""
        return await self.search_establishments(name=query, **kwargs)

    async def search_establishments(
        self,
        name: Optional[str] = None,
        address: Optional[str] = None,
        postcode: Optional[str] = None,
        business_type_id: Optional[int] = None,
        rating_value: Optional[str] = None,
        local_authority_id: Optional[int] = None,
        page_number: int = 1,
        page_size: int = 20,
    ) -> list[FoodEstablishment]:
        """Search food establishments."""
        params: dict[str, Any] = {
            "pageNumber": page_number,
            "pageSize": page_size,
        }
        if name:
            params["name"] = name
        if address:
            params["address"] = address
        if postcode:
            params["postcode"] = postcode.replace(" ", "").upper()
        if business_type_id is not None:
            params["businessTypeId"] = business_type_id
        if rating_value:
            params["ratingValue"] = rating_value
        if local_authority_id is not None:
            params["localAuthorityId"] = local_authority_id

        data = as_dict(await self.get("/Establishments", params=params))
        return [
            self._parse_establishment(item)
            for item in as_list(data.get("establishments"))
            if isinstance(item, dict)
        ]

    async def get_establishment(self, fhrs_id: int) -> Optional[FoodEstablishment]:
        """Get a specific establishment by FHRS ID (None on 404)."""
        try:
            data = as_dict(await self.get(f"/Establishments/{fhrs_id}"))
            return self._parse_establishment(data) if data else None
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

    async def search_by_postcode(
        self,
        postcode: str,
        rating_filter: Optional[str] = None,
    ) -> list[FoodEstablishment]:
        return await self.search_establishments(
            postcode=postcode,
            rating_value=rating_filter,
            page_size=50,
        )

    async def get_poor_ratings(
        self,
        postcode: Optional[str] = None,
        local_authority_id: Optional[int] = None,
    ) -> list[FoodEstablishment]:
        results: list[FoodEstablishment] = []
        for rating in ("0", "1", "2"):
            results.extend(
                await self.search_establishments(
                    postcode=postcode,
                    local_authority_id=local_authority_id,
                    rating_value=rating,
                    page_size=100,
                )
            )
        return results

    async def get_business_types(self) -> list[dict[str, Any]]:
        data = as_dict(await self.get("/BusinessTypes"))
        return [item for item in as_list(data.get("businessTypes")) if isinstance(item, dict)]

    async def get_local_authorities(self) -> list[dict[str, Any]]:
        data = as_dict(await self.get("/Authorities"))
        return [item for item in as_list(data.get("authorities")) if isinstance(item, dict)]

    async def get_ratings_summary(self, postcode: Optional[str] = None) -> dict[str, Any]:
        establishments = await self.search_establishments(postcode=postcode, page_size=100)
        ratings: dict[str, int] = {}
        for est in establishments:
            rating = est.rating_value or "Unknown"
            ratings[rating] = ratings.get(rating, 0) + 1
        return {
            "postcode": postcode,
            "total_establishments": len(establishments),
            "rating_distribution": ratings,
            "average_rating": self._calculate_average_rating(establishments),
        }

    def _calculate_average_rating(
        self,
        establishments: list[FoodEstablishment],
    ) -> Optional[float]:
        numeric_ratings = [
            int(est.rating_value)
            for est in establishments
            if est.rating_value and est.rating_value.isdigit()
        ]
        if not numeric_ratings:
            return None
        return sum(numeric_ratings) / len(numeric_ratings)
