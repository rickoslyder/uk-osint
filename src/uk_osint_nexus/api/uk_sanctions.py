"""UK Sanctions List (OFSI) client with single-flight XML caching.

Data Source: https://www.gov.uk/government/publications/financial-sanctions-consolidated-list-of-targets
Authentication: None required
"""

import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from ..primitives.cache import SingleFlightCache
from ..primitives.resilience import ErrorCode
from .base import APIError, BaseAPIClient


class SanctionedEntity(BaseModel):
    """A sanctioned individual or entity."""

    source: str = "uk_sanctions"
    group_id: Optional[str] = None
    name: str
    entity_type: str
    title: Optional[str] = None
    name_parts: Optional[dict[str, str]] = None
    gender: Optional[str] = None
    date_of_birth: Optional[str] = None
    place_of_birth: Optional[str] = None
    nationality: Optional[str] = None
    passport_details: Optional[str] = None
    national_id: Optional[str] = None
    entity_subtype: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)
    addresses: list[dict[str, Any]] = Field(default_factory=list)
    regime: Optional[str] = None
    listed_on: Optional[date] = None
    last_updated: Optional[date] = None
    uk_statement: Optional[str] = None
    legal_basis: Optional[str] = None
    un_reference: Optional[str] = None
    raw_data: Optional[dict[str, Any]] = None


def _local_tag(tag: str) -> str:
    """Strip XML namespace prefix from an ElementTree tag."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


class UKSanctionsClient(BaseAPIClient):
    """Client for searching the UK Consolidated Sanctions List."""

    SANCTIONS_LIST_URL = "https://assets.publishing.service.gov.uk/media/consolidated-list-xml"
    BACKUP_URL = "https://ofsistorage.blob.core.windows.net/publishlive/2022format/ConList.xml"
    _CACHE_KEY = "consolidated_sanctions_list"

    def __init__(self, cache_duration: float = 3600.0, **kwargs: Any):
        super().__init__(
            base_url="https://assets.publishing.service.gov.uk",
            api_key=None,
            rate_limit=kwargs.pop("rate_limit", 0.5),
            timeout=kwargs.pop("timeout", 60.0),
            **kwargs,
        )
        self._cache_duration = cache_duration
        self._list_cache: SingleFlightCache[str, list[SanctionedEntity]] = SingleFlightCache(
            ttl_seconds=cache_duration,
            max_entries=4,
            stale_on_error=True,
            clock=self._clock,
        )
        self._last_loaded_utc: Optional[datetime] = None

    @property
    def source_name(self) -> str:
        return "uk_sanctions"

    def _parse_entity_from_xml(
        self,
        element: ET.Element,
        ns: dict[str, str],
    ) -> Optional[SanctionedEntity]:
        """Parse a single target element from XML."""
        group_id = element.get("GroupId")
        individual = element.find(".//Individual", ns)
        entity = element.find(".//Entity", ns)

        if individual is not None:
            return self._parse_individual(element, individual, group_id, ns)
        if entity is not None:
            return self._parse_entity_record(element, entity, group_id, ns)
        return None

    def _parse_individual(
        self,
        target: ET.Element,
        individual: ET.Element,
        group_id: Optional[str],
        ns: dict[str, str],
    ) -> SanctionedEntity:
        """Parse individual target from XML."""
        names: list[str] = []
        name_parts: dict[str, str] = {}
        for name in individual.findall(".//Name", ns):
            parts: list[str] = []
            for part in name.findall(".//NamePart", ns):
                part_text = (part.text or "").strip()
                part_type = part.get("NamePartType", "")
                if part_text:
                    parts.append(part_text)
                    if part_type:
                        name_parts[part_type] = part_text
            if parts:
                names.append(" ".join(parts))

        primary_name = names[0] if names else "Unknown"
        aliases = names[1:] if len(names) > 1 else []
        dob_elem = individual.find(".//DOB", ns)
        nat_elem = individual.find(".//Nationality", ns)
        regime_elem = target.find(".//Regime", ns)

        return SanctionedEntity(
            source=self.source_name,
            group_id=group_id,
            name=primary_name,
            entity_type="Individual",
            name_parts=name_parts or None,
            date_of_birth=dob_elem.text if dob_elem is not None else None,
            nationality=nat_elem.text if nat_elem is not None else None,
            aliases=aliases,
            addresses=self._parse_addresses(target, ns),
            regime=regime_elem.text if regime_elem is not None else None,
            raw_data={"group_id": group_id},
        )

    def _parse_entity_record(
        self,
        target: ET.Element,
        entity: ET.Element,
        group_id: Optional[str],
        ns: dict[str, str],
    ) -> SanctionedEntity:
        """Parse non-individual entity target from XML."""
        names: list[str] = []
        for name in entity.findall(".//Name", ns):
            parts = [(part.text or "").strip() for part in name.findall(".//NamePart", ns)]
            parts = [p for p in parts if p]
            if parts:
                names.append(" ".join(parts))

        primary_name = names[0] if names else "Unknown"
        aliases = names[1:] if len(names) > 1 else []
        subtype_elem = entity.find(".//EntitySubType", ns)
        regime_elem = target.find(".//Regime", ns)

        return SanctionedEntity(
            source=self.source_name,
            group_id=group_id,
            name=primary_name,
            entity_type="Entity",
            entity_subtype=subtype_elem.text if subtype_elem is not None else None,
            aliases=aliases,
            addresses=self._parse_addresses(target, ns),
            regime=regime_elem.text if regime_elem is not None else None,
            raw_data={"group_id": group_id},
        )

    def _parse_addresses(self, target: ET.Element, ns: dict[str, str]) -> list[dict[str, Any]]:
        """Parse addresses from target element."""
        addresses: list[dict[str, Any]] = []
        for addr in target.findall(".//Address", ns):
            addr_dict = {_local_tag(child.tag): child.text for child in addr}
            if addr_dict:
                addresses.append(addr_dict)
        return addresses

    def _parse_sanctions_xml(self, xml_content: str) -> list[SanctionedEntity]:
        """Parse full OFSI XML payload into ``SanctionedEntity`` list (pure)."""
        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError as exc:
            raise APIError(
                f"{self.source_name}: invalid XML payload: {exc}",
                error_code=ErrorCode.PARSE_ERROR,
                source=self.source_name,
            ) from exc

        ns: dict[str, str] = {}
        if root.tag.startswith("{"):
            ns_uri = root.tag[1 : root.tag.index("}")]
            ns = {"": ns_uri}

        entities: list[SanctionedEntity] = []
        for elem in root.iter():
            local = _local_tag(elem.tag)
            if local in ("Target", "FinancialSanctionsTarget"):
                parsed = self._parse_entity_from_xml(elem, ns)
                if parsed is not None:
                    entities.append(parsed)
        return entities

    async def _fetch_sanctions_xml(self) -> list[SanctionedEntity]:
        """Download and parse the consolidated sanctions list with URL fallback."""
        last_error: Optional[APIError] = None
        for url in (self.BACKUP_URL, self.SANCTIONS_LIST_URL):
            try:
                xml_content = await self.get_text(
                    url,
                    headers={"Accept": "application/xml, text/xml, */*"},
                )
                entities = self._parse_sanctions_xml(xml_content)
                self._last_loaded_utc = datetime.now(timezone.utc)
                return entities
            except APIError as exc:
                last_error = exc
                if exc.error_code == ErrorCode.CIRCUIT_OPEN:
                    raise
        assert last_error is not None
        raise last_error

    async def _load_sanctions_list(self) -> list[SanctionedEntity]:
        """Return cached sanctions list using single-flight deduplication (anti-stampede)."""
        return await self._list_cache.get_or_load(self._CACHE_KEY, self._fetch_sanctions_xml)

    async def search(self, query: str, **kwargs: Any) -> list[SanctionedEntity]:
        """Search the sanctions list by name."""
        return await self.search_by_name(query, **kwargs)

    async def search_by_name(
        self,
        name: str,
        include_aliases: bool = True,
        entity_type: Optional[str] = None,
    ) -> list[SanctionedEntity]:
        """Search sanctions list by name."""
        entities = await self._load_sanctions_list()
        name_lower = name.lower()
        results: list[SanctionedEntity] = []

        for entity in entities:
            if entity_type and entity.entity_type != entity_type:
                continue
            if name_lower in entity.name.lower():
                results.append(entity)
                continue
            if include_aliases and any(name_lower in alias.lower() for alias in entity.aliases):
                results.append(entity)

        return results

    async def check_sanctions(
        self,
        name: str,
        date_of_birth: Optional[str] = None,
    ) -> dict[str, Any]:
        """Check if a name appears on the sanctions list."""
        matches = await self.search_by_name(name)
        if date_of_birth and matches:
            dob_matches = [
                m for m in matches if m.date_of_birth and date_of_birth in m.date_of_birth
            ]
            if dob_matches:
                matches = dob_matches

        return {
            "name": name,
            "is_sanctioned": len(matches) > 0,
            "match_count": len(matches),
            "matches": matches,
            "check_date": datetime.now(timezone.utc).isoformat(),
        }

    async def get_by_regime(self, regime: str) -> list[SanctionedEntity]:
        """Get all sanctions for a specific regime."""
        entities = await self._load_sanctions_list()
        regime_lower = regime.lower()
        return [e for e in entities if e.regime and regime_lower in e.regime.lower()]

    async def get_statistics(self) -> dict[str, Any]:
        """Get statistics about the sanctions list."""
        entities = await self._load_sanctions_list()
        individuals = [e for e in entities if e.entity_type == "Individual"]
        entities_list = [e for e in entities if e.entity_type == "Entity"]

        regimes: dict[str, int] = {}
        for entity in entities:
            regime = entity.regime or "Unknown"
            regimes[regime] = regimes.get(regime, 0) + 1

        return {
            "total_entries": len(entities),
            "individuals": len(individuals),
            "entities": len(entities_list),
            "regimes": regimes,
            "last_loaded": self._last_loaded_utc.isoformat() if self._last_loaded_utc else None,
        }
