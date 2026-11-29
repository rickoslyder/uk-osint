"""MOT History API client.

API Documentation: https://dvsa.github.io/mot-history-api-documentation/
Authentication: API key via x-api-key header
"""

from typing import Any, Optional

from ..models.entities import Vehicle
from ..primitives.parsing import as_list, normalize_registration, parse_date, parse_int
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class MOTHistoryClient(BaseAPIClient):
    """Client for the DVSA MOT History API."""

    BASE_URL = "https://beta.check-mot.service.gov.uk"

    def __init__(self, api_key: Optional[str] = None, **kwargs: Any):
        self._api_key = api_key
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )

    def _get_headers(self) -> dict[str, str]:
        """Get headers with x-api-key authentication."""
        headers = {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }
        if self._api_key:
            headers["x-api-key"] = self._api_key
        return headers

    @property
    def source_name(self) -> str:
        return "mot_history"

    def _parse_vehicle(self, data: dict[str, Any]) -> Vehicle:
        """Parse vehicle data from MOT API response."""
        mot_history: list[dict[str, Any]] = []
        for test in as_list(data.get("motTests")):
            if not isinstance(test, dict):
                continue
            defects_raw = as_list(test.get("defects")) or as_list(test.get("rfrAndComments"))
            defects = [
                {
                    "type": d.get("type"),
                    "text": d.get("text"),
                    "dangerous": bool(d.get("dangerous", False)),
                }
                for d in defects_raw
                if isinstance(d, dict)
            ]
            mot_history.append(
                {
                    "test_date": test.get("completedDate"),
                    "expiry_date": test.get("expiryDate"),
                    "odometer_value": test.get("odometerValue"),
                    "odometer_unit": test.get("odometerUnit"),
                    "test_result": test.get("testResult"),
                    "mot_test_number": test.get("motTestNumber"),
                    "defects": defects,
                }
            )

        mot_status: Optional[str] = None
        mot_expiry = None
        if mot_history:
            latest = mot_history[0]
            mot_status = latest.get("test_result")
            mot_expiry = parse_date(latest.get("expiry_date"))

        return Vehicle(
            source=self.source_name,
            registration_number=str(data.get("registration") or "").upper(),
            make=data.get("make"),
            model=data.get("model"),
            colour=data.get("primaryColour"),
            fuel_type=data.get("fuelType"),
            year_of_manufacture=parse_int(data.get("manufactureYear")),
            date_of_first_registration=parse_date(data.get("firstUsedDate")),
            mot_status=mot_status,
            mot_expiry_date=mot_expiry,
            mot_history=mot_history,
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[Vehicle]:
        """Search by vehicle registration number."""
        return await self.get_vehicle_mot_history(query)

    async def get_vehicle_mot_history(self, registration: str) -> list[Vehicle]:
        """Get MOT history for a vehicle by registration number (empty list on 404)."""
        clean_reg = normalize_registration(registration)
        try:
            data = await self.get(
                "/trade/vehicles/mot-tests",
                params={"registration": clean_reg},
            )
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        if isinstance(data, list):
            return [self._parse_vehicle(item) for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and data:
            return [self._parse_vehicle(data)]
        return []

    async def get_mot_history_by_vin(self, vin: str) -> list[Vehicle]:
        """Get MOT history by Vehicle Identification Number (VIN)."""
        clean_vin = normalize_registration(vin)
        try:
            data = await self.get("/trade/vehicles/mot-tests", params={"vin": clean_vin})
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return []
            raise

        if isinstance(data, list):
            return [self._parse_vehicle(item) for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and data:
            return [self._parse_vehicle(data)]
        return []

    async def check_mot_status(self, registration: str) -> dict[str, Any]:
        """Quick check of current MOT status for a vehicle."""
        vehicles = await self.get_vehicle_mot_history(registration)
        if not vehicles:
            return {
                "registration": registration.upper(),
                "found": False,
                "mot_status": "unknown",
                "message": "Vehicle not found in MOT database",
            }
        vehicle = vehicles[0]
        return {
            "registration": vehicle.registration_number,
            "found": True,
            "make": vehicle.make,
            "model": vehicle.model,
            "mot_status": vehicle.mot_status,
            "mot_expiry_date": str(vehicle.mot_expiry_date) if vehicle.mot_expiry_date else None,
            "test_count": len(vehicle.mot_history),
        }
