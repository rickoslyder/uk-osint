"""DVLA Vehicle Enquiry Service (VES) API client.

API Documentation: https://developer-portal.driver-vehicle-licensing.api.gov.uk/
Authentication: API key via x-api-key header
"""

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel

from ..primitives.parsing import as_dict, normalize_registration, parse_date, parse_int
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class DVLAVehicle(BaseModel):
    """Vehicle details from DVLA."""

    source: str = "dvla_vehicle"
    registration_number: str
    make: Optional[str] = None
    colour: Optional[str] = None
    fuel_type: Optional[str] = None
    tax_status: Optional[str] = None
    tax_due_date: Optional[date] = None
    mot_status: Optional[str] = None
    mot_expiry_date: Optional[date] = None
    year_of_manufacture: Optional[int] = None
    engine_capacity: Optional[int] = None
    co2_emissions: Optional[int] = None
    vehicle_type: Optional[str] = None
    wheelplan: Optional[str] = None
    date_of_first_registration: Optional[date] = None
    month_of_first_registration: Optional[str] = None
    type_approval: Optional[str] = None
    revenue_weight: Optional[int] = None
    marked_for_export: bool = False
    raw_data: Optional[dict[str, Any]] = None


class DVLAVehicleClient(BaseAPIClient):
    """Client for the DVLA Vehicle Enquiry Service API."""

    BASE_URL = "https://driver-vehicle-licensing.api.gov.uk/vehicle-enquiry/v1"

    def __init__(self, api_key: Optional[str] = None, **kwargs: Any):
        self._api_key = api_key
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 2.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "dvla_vehicle"

    def _get_headers(self) -> dict[str, str]:
        """Override to use x-api-key header."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }
        if self._api_key:
            headers["x-api-key"] = self._api_key
        return headers

    def _parse_vehicle(self, data: dict[str, Any]) -> DVLAVehicle:
        """Parse vehicle data from DVLA API response."""
        return DVLAVehicle(
            source=self.source_name,
            registration_number=str(data.get("registrationNumber") or "").upper(),
            make=data.get("make"),
            colour=data.get("colour"),
            fuel_type=data.get("fuelType"),
            tax_status=data.get("taxStatus"),
            tax_due_date=parse_date(data.get("taxDueDate")),
            mot_status=data.get("motStatus"),
            mot_expiry_date=parse_date(data.get("motExpiryDate")),
            year_of_manufacture=parse_int(data.get("yearOfManufacture")),
            engine_capacity=parse_int(data.get("engineCapacity")),
            co2_emissions=parse_int(data.get("co2Emissions")),
            vehicle_type=data.get("typeApproval"),
            wheelplan=data.get("wheelplan"),
            date_of_first_registration=parse_date(data.get("dateOfLastV5CIssued")),
            month_of_first_registration=data.get("monthOfFirstRegistration"),
            type_approval=data.get("typeApproval"),
            revenue_weight=parse_int(data.get("revenueWeight")),
            marked_for_export=bool(data.get("markedForExport", False)),
            raw_data=data,
        )

    async def search(self, query: str, **kwargs: Any) -> list[DVLAVehicle]:
        """Search by vehicle registration number."""
        vehicle = await self.get_vehicle(query)
        return [vehicle] if vehicle else []

    async def get_vehicle(self, registration: str) -> Optional[DVLAVehicle]:
        """Get vehicle details by registration number (None on 404)."""
        clean_reg = normalize_registration(registration)
        try:
            data = as_dict(
                await self.post("/vehicles", json_data={"registrationNumber": clean_reg})
            )
        except APIError as exc:
            if exc.error_code == ErrorCode.NOT_FOUND:
                return None
            raise

        if not data:
            return None
        return self._parse_vehicle(data)

    async def check_tax_status(self, registration: str) -> dict[str, Any]:
        """Quick check of current tax status for a vehicle."""
        vehicle = await self.get_vehicle(registration)
        if not vehicle:
            return {
                "registration": registration.upper(),
                "found": False,
                "tax_status": "unknown",
                "message": "Vehicle not found",
            }
        return {
            "registration": vehicle.registration_number,
            "found": True,
            "make": vehicle.make,
            "colour": vehicle.colour,
            "tax_status": vehicle.tax_status,
            "tax_due_date": str(vehicle.tax_due_date) if vehicle.tax_due_date else None,
            "mot_status": vehicle.mot_status,
            "mot_expiry_date": str(vehicle.mot_expiry_date) if vehicle.mot_expiry_date else None,
        }

    async def is_taxed(self, registration: str) -> bool:
        """Check if a vehicle is currently taxed."""
        vehicle = await self.get_vehicle(registration)
        return vehicle.tax_status == "Taxed" if vehicle else False

    async def is_mot_valid(self, registration: str) -> bool:
        """Check if a vehicle has a valid MOT."""
        vehicle = await self.get_vehicle(registration)
        return vehicle.mot_status == "Valid" if vehicle else False
