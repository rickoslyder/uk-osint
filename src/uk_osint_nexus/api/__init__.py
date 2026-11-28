"""API clients for UK OSINT data sources."""

from ..primitives.resilience import CircuitBreaker, CircuitBreakerConfig, CircuitState, ErrorCode
from .base import APIError, BaseAPIClient, RateLimiter
from .charity_commission import Charity, CharityCommissionClient, Trustee
from .companies_house import CompaniesHouseClient
from .companies_house_extended import (
    CompaniesHouseExtendedClient,
    CompanyCharge,
    DisqualifiedDirector,
    OverseasEntity,
    PersonWithSignificantControl,
)
from .contracts_finder import ContractsFinderClient
from .cqc import CQCClient, CQCLocation, CQCProvider
from .dvla_vehicle import DVLAVehicle, DVLAVehicleClient
from .electoral_commission import ElectoralCommissionClient, PoliticalDonation
from .fca_register import FCAFirm, FCAIndividual, FCARegisterClient
from .food_standards import FoodEstablishment, FoodStandardsClient
from .gazette import GazetteClient, GazetteNotice
from .insolvency_service import InsolvencyRecord, InsolvencyServiceClient
from .land_registry import LandRegistryClient, PropertyTransaction
from .mot_history import MOTHistoryClient
from .police_data import Crime, PoliceDataClient, StopAndSearch
from .uk_sanctions import SanctionedEntity, UKSanctionsClient

__all__ = [
    "APIError",
    "BaseAPIClient",
    "Charity",
    "CharityCommissionClient",
    "CircuitBreaker",
    "CircuitBreakerConfig",
    "CircuitState",
    "CompaniesHouseClient",
    "CompaniesHouseExtendedClient",
    "CompanyCharge",
    "ContractsFinderClient",
    "CQCClient",
    "CQCLocation",
    "CQCProvider",
    "Crime",
    "DisqualifiedDirector",
    "DVLAVehicle",
    "DVLAVehicleClient",
    "ElectoralCommissionClient",
    "ErrorCode",
    "FCAFirm",
    "FCAIndividual",
    "FCARegisterClient",
    "FoodEstablishment",
    "FoodStandardsClient",
    "GazetteClient",
    "GazetteNotice",
    "InsolvencyRecord",
    "InsolvencyServiceClient",
    "LandRegistryClient",
    "MOTHistoryClient",
    "OverseasEntity",
    "PersonWithSignificantControl",
    "PoliceDataClient",
    "PoliticalDonation",
    "PropertyTransaction",
    "RateLimiter",
    "SanctionedEntity",
    "StopAndSearch",
    "Trustee",
    "UKSanctionsClient",
]
