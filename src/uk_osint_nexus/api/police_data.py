"""UK Police Data API client.

API Documentation: https://data.police.uk/docs/
Authentication: None required
"""

from typing import Any, Optional
from urllib.parse import quote

from pydantic import BaseModel

from ..primitives.cache import SingleFlightCache
from ..primitives.parsing import as_dict, parse_float
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class Crime(BaseModel):
    """A recorded crime."""

    source: str = "police_data"
    crime_id: Optional[str] = None
    category: str
    location_type: Optional[str] = None
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    street_name: Optional[str] = None
    month: str
    outcome_status: Optional[str] = None
    outcome_date: Optional[str] = None
    context: Optional[str] = None
    persistent_id: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class StopAndSearch(BaseModel):
    """A stop and search record."""

    source: str = "police_data"
    type: str
    datetime: Optional[str] = None
    outcome: Optional[str] = None
    outcome_linked_to_object: Optional[bool] = None
    involved_person: Optional[bool] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    street_name: Optional[str] = None
    gender: Optional[str] = None
    age_range: Optional[str] = None
    self_defined_ethnicity: Optional[str] = None
    officer_defined_ethnicity: Optional[str] = None
    legislation: Optional[str] = None
    object_of_search: Optional[str] = None
    operation: Optional[bool] = None
    operation_name: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class PoliceDataClient(BaseAPIClient):
    """Client for the UK Police Data API."""

    BASE_URL = "https://data.police.uk/api"
    POSTCODES_IO_BASE = "https://api.postcodes.io/postcodes"

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )
        self._postcode_cache: SingleFlightCache[str, Optional[dict[str, float]]] = (
            SingleFlightCache(ttl_seconds=86400.0, max_entries=1024, clock=self._clock)
        )

    @property
    def source_name(self) -> str:
        return "police_data"

    def _parse_crime(self, data: dict[str, Any]) -> Crime:
        """Parse crime data from API response."""
        location = as_dict(data.get("location"))
        street = as_dict(location.get("street"))
        outcome = as_dict(data.get("outcome_status"))
        raw_id = data.get("id")
        street_name = street.get("name")
        loc_name = location.get("name")
        outcome_cat = outcome.get("category")
        outcome_date = outcome.get("date")

        return Crime(
            source=self.source_name,
            crime_id=str(raw_id) if raw_id is not None else None,
            category=str(data.get("category") or ""),
            location_type=data.get("location_type"),
            location_name=str(loc_name) if loc_name is not None else None,
            latitude=parse_float(location.get("latitude")),
            longitude=parse_float(location.get("longitude")),
            street_name=str(street_name) if street_name is not None else None,
            month=str(data.get("month") or ""),
            outcome_status=str(outcome_cat) if outcome_cat is not None else None,
            outcome_date=str(outcome_date) if outcome_date is not None else None,
            context=data.get("context"),
            persistent_id=data.get("persistent_id"),
            raw_data=data,
        )

    def _parse_stop_search(self, data: dict[str, Any]) -> StopAndSearch:
        """Parse stop and search data from API response."""
        location = as_dict(data.get("location"))
        street = as_dict(location.get("street"))
        street_name = street.get("name")

        return StopAndSearch(
            source=self.source_name,
            type=str(data.get("type") or ""),
            datetime=data.get("datetime"),
            outcome=data.get("outcome"),
            outcome_linked_to_object=data.get("outcome_linked_to_object_of_search"),
            involved_person=data.get("involved_person"),
            latitude=parse_float(location.get("latitude")),
            longitude=parse_float(location.get("longitude")),
            street_name=str(street_name) if street_name is not None else None,
            gender=data.get("gender"),
            age_range=data.get("age_range"),
            self_defined_ethnicity=data.get("self_defined_ethnicity"),
            officer_defined_ethnicity=data.get("officer_defined_ethnicity"),
            legislation=data.get("legislation"),
            object_of_search=data.get("object_of_search"),
            operation=data.get("operation"),
            operation_name=data.get("operation_name"),
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[Crime]:
        """Search by postcode."""
        return await self.get_crimes_by_postcode(query, **kwargs)

    async def get_crimes_at_location(
        self,
        lat: float,
        lng: float,
        date: Optional[str] = None,
        category: str = "all-crime",
    ) -> list[Crime]:
        """Get crimes at a specific location."""
        params: dict[str, Any] = {"lat": lat, "lng": lng}
        if date:
            params["date"] = date

        encoded_cat = quote(category, safe="")
        try:
            data = await self.get(f"/crimes-street/{encoded_cat}", params=params)
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        if isinstance(data, list):
            return [self._parse_crime(item) for item in data if isinstance(item, dict)]
        return []

    async def get_crimes_by_postcode(
        self,
        postcode: str,
        date: Optional[str] = None,
        category: str = "all-crime",
    ) -> list[Crime]:
        """Get crimes near a postcode."""
        coords = await self._postcode_to_coords(postcode)
        if not coords:
            return []
        return await self.get_crimes_at_location(
            lat=coords["lat"],
            lng=coords["lng"],
            date=date,
            category=category,
        )

    async def _postcode_to_coords(self, postcode: str) -> Optional[dict[str, float]]:
        """Convert UK postcode to coordinates via postcodes.io (single-flight cached)."""
        compact = postcode.replace(" ", "").upper()

        async def _fetch() -> Optional[dict[str, float]]:
            try:
                encoded = quote(compact, safe="")
                data = as_dict(await self.get(f"{self.POSTCODES_IO_BASE}/{encoded}"))
            except APIError as exc:
                if exc.error_code == ErrorCode.NOT_FOUND:
                    return None
                raise

            result = as_dict(data.get("result"))
            lat = parse_float(result.get("latitude"))
            lng = parse_float(result.get("longitude"))
            if lat is None or lng is None:
                return None
            return {"lat": lat, "lng": lng}

        return await self._postcode_cache.get_or_load(compact, _fetch)

    async def get_stop_and_search(
        self,
        lat: float,
        lng: float,
        date: Optional[str] = None,
    ) -> list[StopAndSearch]:
        """Get stop and search data at a location."""
        params: dict[str, Any] = {"lat": lat, "lng": lng}
        if date:
            params["date"] = date

        try:
            data = await self.get("/stops-street", params=params)
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        if isinstance(data, list):
            return [self._parse_stop_search(item) for item in data if isinstance(item, dict)]
        return []

    async def get_stop_and_search_by_postcode(
        self,
        postcode: str,
        date: Optional[str] = None,
    ) -> list[StopAndSearch]:
        """Get stop and search data near a postcode."""
        coords = await self._postcode_to_coords(postcode)
        if not coords:
            return []
        return await self.get_stop_and_search(lat=coords["lat"], lng=coords["lng"], date=date)

    async def get_crime_categories(self) -> list[dict[str, Any]]:
        """Get list of available crime categories."""
        data = await self.get("/crime-categories")
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    async def get_forces(self) -> list[dict[str, Any]]:
        """Get list of police forces."""
        data = await self.get("/forces")
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    async def get_crime_summary(
        self,
        postcode: str,
        months: int = 3,
    ) -> dict[str, Any]:
        """Get a summary of crimes near a postcode."""
        crimes = await self.get_crimes_by_postcode(postcode)
        summary: dict[str, int] = {}
        for crime in crimes:
            summary[crime.category] = summary.get(crime.category, 0) + 1
        return {
            "postcode": postcode,
            "total_crimes": len(crimes),
            "by_category": summary,
        }
