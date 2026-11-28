"""HM Land Registry Price Paid Data API client.

API Documentation: https://landregistry.data.gov.uk/
Authentication: None required
"""

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel

from ..primitives.parsing import (
    as_dict,
    as_list,
    escape_sparql_literal,
    normalize_postcode,
    parse_date,
    parse_int,
)
from .base import BaseAPIClient


class PropertyTransaction(BaseModel):
    """A property sale transaction."""

    source: str = "land_registry"
    transaction_id: Optional[str] = None
    price: int
    transaction_date: Optional[date] = None
    property_type: Optional[str] = None
    property_type_name: Optional[str] = None
    old_new: Optional[str] = None
    is_new_build: bool = False
    tenure: Optional[str] = None
    tenure_name: Optional[str] = None
    primary_addressable_object: Optional[str] = None
    secondary_addressable_object: Optional[str] = None
    street: Optional[str] = None
    locality: Optional[str] = None
    town: Optional[str] = None
    district: Optional[str] = None
    county: Optional[str] = None
    postcode: Optional[str] = None
    full_address: Optional[str] = None
    ppd_category: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


class LandRegistryClient(BaseAPIClient):
    """Client for HM Land Registry Price Paid Data."""

    BASE_URL = "https://landregistry.data.gov.uk"

    PROPERTY_TYPES: dict[str, str] = {
        "D": "Detached",
        "S": "Semi-detached",
        "T": "Terraced",
        "F": "Flat/Maisonette",
        "O": "Other",
    }

    TENURE_TYPES: dict[str, str] = {
        "F": "Freehold",
        "L": "Leasehold",
    }

    def __init__(self, **kwargs: Any):
        super().__init__(
            base_url=self.BASE_URL,
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 1.0),
            **kwargs,
        )

    @property
    def source_name(self) -> str:
        return "land_registry"

    @staticmethod
    def _binding_value(data: dict[str, Any], key: str) -> Optional[str]:
        val = as_dict(data.get(key)).get("value")
        return str(val) if val is not None else None

    def _parse_transaction(self, data: dict[str, Any]) -> PropertyTransaction:
        """Parse transaction from SPARQL JSON binding."""
        prop_uri = self._binding_value(data, "propertyType")
        prop_type = prop_uri.split("/")[-1] if prop_uri else None

        tenure_uri = self._binding_value(data, "estateType")
        tenure = tenure_uri.split("/")[-1] if tenure_uri else None

        paon = self._binding_value(data, "paon")
        saon = self._binding_value(data, "saon")
        street = self._binding_value(data, "street")
        locality = self._binding_value(data, "locality")
        town = self._binding_value(data, "town")
        district = self._binding_value(data, "district")
        county = self._binding_value(data, "county")
        postcode = self._binding_value(data, "postcode")
        new_build = self._binding_value(data, "newBuild")

        address_parts = [paon, saon, street, locality, town, district, county, postcode]
        full_address = ", ".join(p for p in address_parts if p)

        return PropertyTransaction(
            source=self.source_name,
            transaction_id=self._binding_value(data, "transactionId"),
            price=parse_int(self._binding_value(data, "pricePaid"), 0) or 0,
            transaction_date=parse_date(self._binding_value(data, "transactionDate")),
            property_type=prop_type,
            property_type_name=self.PROPERTY_TYPES.get(prop_type) if prop_type else None,
            old_new=new_build,
            is_new_build=new_build == "Y",
            tenure=tenure,
            tenure_name=self.TENURE_TYPES.get(tenure) if tenure else None,
            primary_addressable_object=paon,
            secondary_addressable_object=saon,
            street=street,
            locality=locality,
            town=town,
            district=district,
            county=county,
            postcode=postcode,
            full_address=full_address,
            raw_data=data,
        )

    def _build_postcode_sparql(
        self,
        postcode: str,
        limit: int = 50,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
    ) -> str:
        """Build a safely escaped SPARQL query for a UK postcode (pure)."""
        safe_postcode = escape_sparql_literal(normalize_postcode(postcode))
        safe_limit = max(1, min(int(limit), 500))
        filters = [f'?postcode = "{safe_postcode}"']
        if min_price is not None:
            filters.append(f"?pricePaid >= {int(min_price)}")
        if max_price is not None:
            filters.append(f"?pricePaid <= {int(max_price)}")
        filter_clause = " && ".join(filters)

        return f"""
        PREFIX lrppi: <http://landregistry.data.gov.uk/def/ppi/>
        PREFIX lrcommon: <http://landregistry.data.gov.uk/def/common/>

        SELECT ?transactionId ?pricePaid ?transactionDate ?propertyType ?estateType
               ?newBuild ?paon ?saon ?street ?locality ?town ?district ?county ?postcode
        WHERE {{
            ?transaction lrppi:pricePaid ?pricePaid ;
                         lrppi:transactionDate ?transactionDate ;
                         lrppi:propertyAddress ?address .

            ?address lrcommon:postcode ?postcode .

            OPTIONAL {{ ?transaction lrppi:transactionId ?transactionId }}
            OPTIONAL {{ ?transaction lrppi:propertyType ?propertyType }}
            OPTIONAL {{ ?transaction lrppi:estateType ?estateType }}
            OPTIONAL {{ ?transaction lrppi:newBuild ?newBuild }}
            OPTIONAL {{ ?address lrcommon:paon ?paon }}
            OPTIONAL {{ ?address lrcommon:saon ?saon }}
            OPTIONAL {{ ?address lrcommon:street ?street }}
            OPTIONAL {{ ?address lrcommon:locality ?locality }}
            OPTIONAL {{ ?address lrcommon:town ?town }}
            OPTIONAL {{ ?address lrcommon:district ?district }}
            OPTIONAL {{ ?address lrcommon:county ?county }}

            FILTER({filter_clause})
        }}
        ORDER BY DESC(?transactionDate)
        LIMIT {safe_limit}
        """

    def _build_street_sparql(
        self,
        street: str,
        town: Optional[str] = None,
        limit: int = 50,
    ) -> str:
        """Build a safely escaped SPARQL query for a street name (pure)."""
        safe_street = escape_sparql_literal(street.upper().strip())
        safe_limit = max(1, min(int(limit), 500))
        filters = [f'CONTAINS(UCASE(?street), "{safe_street}")']
        if town:
            safe_town = escape_sparql_literal(town.upper().strip())
            filters.append(f'CONTAINS(UCASE(?town), "{safe_town}")')
        filter_clause = " && ".join(filters)

        return f"""
        PREFIX lrppi: <http://landregistry.data.gov.uk/def/ppi/>
        PREFIX lrcommon: <http://landregistry.data.gov.uk/def/common/>

        SELECT ?transactionId ?pricePaid ?transactionDate ?propertyType ?estateType
               ?newBuild ?paon ?saon ?street ?locality ?town ?district ?county ?postcode
        WHERE {{
            ?transaction lrppi:pricePaid ?pricePaid ;
                         lrppi:transactionDate ?transactionDate ;
                         lrppi:propertyAddress ?address .

            ?address lrcommon:street ?street .
            OPTIONAL {{ ?address lrcommon:postcode ?postcode }}
            OPTIONAL {{ ?transaction lrppi:transactionId ?transactionId }}
            OPTIONAL {{ ?transaction lrppi:propertyType ?propertyType }}
            OPTIONAL {{ ?transaction lrppi:estateType ?estateType }}
            OPTIONAL {{ ?transaction lrppi:newBuild ?newBuild }}
            OPTIONAL {{ ?address lrcommon:paon ?paon }}
            OPTIONAL {{ ?address lrcommon:saon ?saon }}
            OPTIONAL {{ ?address lrcommon:locality ?locality }}
            OPTIONAL {{ ?address lrcommon:town ?town }}
            OPTIONAL {{ ?address lrcommon:district ?district }}
            OPTIONAL {{ ?address lrcommon:county ?county }}

            FILTER({filter_clause})
        }}
        ORDER BY DESC(?transactionDate)
        LIMIT {safe_limit}
        """

    async def search(self, query: str, **kwargs: Any) -> list[PropertyTransaction]:
        """Search by postcode."""
        return await self.search_by_postcode(query, **kwargs)

    async def search_by_postcode(
        self,
        postcode: str,
        limit: int = 50,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
    ) -> list[PropertyTransaction]:
        """Search property transactions by postcode."""
        query = self._build_postcode_sparql(
            postcode=postcode,
            limit=limit,
            min_price=min_price,
            max_price=max_price,
        )
        return await self._execute_sparql(query)

    async def search_by_street(
        self,
        street: str,
        town: Optional[str] = None,
        limit: int = 50,
    ) -> list[PropertyTransaction]:
        """Search property transactions by street name."""
        query = self._build_street_sparql(street=street, town=town, limit=limit)
        return await self._execute_sparql(query)

    async def _execute_sparql(self, query: str) -> list[PropertyTransaction]:
        """Execute SPARQL query via shared BaseAPIClient transport."""
        data = as_dict(
            await self.get(
                "/sparql",
                params={"query": query, "output": "json"},
                headers={"Accept": "application/sparql-results+json"},
            )
        )
        bindings = as_list(as_dict(data.get("results")).get("bindings"))
        return [
            self._parse_transaction(binding)
            for binding in bindings
            if isinstance(binding, dict)
        ]

    async def get_average_price(
        self,
        postcode: str,
        property_type: Optional[str] = None,
    ) -> dict[str, Any]:
        """Get average property price for a postcode."""
        transactions = await self.search_by_postcode(postcode, limit=100)
        if property_type:
            transactions = [t for t in transactions if t.property_type == property_type]

        if not transactions:
            return {
                "postcode": postcode,
                "count": 0,
                "average_price": None,
                "min_price": None,
                "max_price": None,
                "most_recent": None,
            }

        prices = [t.price for t in transactions]
        dated = [t.transaction_date for t in transactions if t.transaction_date is not None]
        return {
            "postcode": postcode,
            "count": len(prices),
            "average_price": sum(prices) // len(prices),
            "min_price": min(prices),
            "max_price": max(prices),
            "most_recent": max(dated) if dated else None,
        }
