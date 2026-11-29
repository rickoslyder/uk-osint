"""Entity correlation engine for linking records across data sources (pure, zero I/O)."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Optional

from ..models.entities import (
    Address,
    Company,
    Contract,
    EntityType,
    LegalCase,
    Officer,
    SearchResult,
    Vehicle,
)

# Standalone noise tokens stripped only on whole-word boundaries (never inside surnames).
_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "LIMITED",
        "LTD",
        "PLC",
        "LLP",
        "INC",
        "INCORPORATED",
        "COMPANY",
        "CO",
        "THE",
        "MR",
        "MRS",
        "MS",
        "DR",
        "PROF",
    }
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class EntityLink:
    """A link between two entities from different sources."""

    source_entity: SearchResult
    target_entity: SearchResult
    link_type: str
    confidence: float
    evidence: list[str] = field(default_factory=list)


@dataclass
class EntityProfile:
    """Unified profile for an entity aggregated from multiple sources."""

    primary_name: str
    entity_type: EntityType
    sources: list[str] = field(default_factory=list)
    companies: list[Company] = field(default_factory=list)
    officers: list[Officer] = field(default_factory=list)
    legal_cases: list[LegalCase] = field(default_factory=list)
    contracts: list[Contract] = field(default_factory=list)
    vehicles: list[Vehicle] = field(default_factory=list)
    addresses: list[Address] = field(default_factory=list)
    links: list[EntityLink] = field(default_factory=list)
    created_at: datetime = field(default_factory=_utc_now)

    @property
    def total_records(self) -> int:
        return (
            len(self.companies)
            + len(self.officers)
            + len(self.legal_cases)
            + len(self.contracts)
            + len(self.vehicles)
        )


class EntityCorrelator:
    """Correlates entities across different data sources using pure matching heuristics."""

    def __init__(self, min_confidence: float = 0.7):
        self.min_confidence = min_confidence

    def _normalize_name(self, name: str) -> str:
        """Normalize a person or company name using whole-word token stripping."""
        cleaned = re.sub(r"[^A-Z0-9\s]", " ", name.upper())
        tokens = [tok for tok in cleaned.split() if tok not in _NOISE_TOKENS]
        return " ".join(tokens)

    def _name_similarity(self, name1: str, name2: str) -> float:
        """Calculate symmetric similarity in ``[0.0, 1.0]`` between two names."""
        n1 = self._normalize_name(name1)
        n2 = self._normalize_name(name2)
        if not n1 or not n2:
            return 0.0
        if n1 == n2:
            return 1.0
        # SequenceMatcher.ratio() can be mildly asymmetric; average both orders for symmetry.
        r1 = SequenceMatcher(None, n1, n2).ratio()
        r2 = SequenceMatcher(None, n2, n1).ratio()
        return (r1 + r2) / 2.0

    def _address_similarity(
        self,
        addr1: Optional[Address],
        addr2: Optional[Address],
    ) -> float:
        """Calculate similarity in ``[0.0, 1.0]`` between two addresses."""
        if not addr1 or not addr2:
            return 0.0

        if addr1.postal_code and addr2.postal_code:
            pc1 = addr1.postal_code.replace(" ", "").upper()
            pc2 = addr2.postal_code.replace(" ", "").upper()
            if pc1 and pc1 == pc2:
                return 0.9

        str1 = str(addr1).upper()
        str2 = str(addr2).upper()
        if not str1 or not str2:
            return 0.0
        r1 = SequenceMatcher(None, str1, str2).ratio()
        r2 = SequenceMatcher(None, str2, str1).ratio()
        return (r1 + r2) / 2.0

    def find_person_company_links(
        self,
        officers: list[Officer],
        companies: list[Company],
    ) -> list[EntityLink]:
        """Find links between officers and companies."""
        links: list[EntityLink] = []

        for officer in officers:
            for company in companies:
                confidence = 0.0
                evidence: list[str] = []

                if (
                    officer.company_number
                    and company.company_number
                    and officer.company_number.upper() == company.company_number.upper()
                ):
                    confidence = 1.0
                    evidence.append(f"Direct company number match: {officer.company_number}")

                if officer.company_name and company.company_name:
                    name_sim = self._name_similarity(officer.company_name, company.company_name)
                    if name_sim > 0.8:
                        confidence = max(confidence, name_sim)
                        evidence.append(
                            f"Company name match: {officer.company_name} ≈ {company.company_name}"
                        )

                if confidence >= self.min_confidence:
                    links.append(
                        EntityLink(
                            source_entity=SearchResult(
                                entity_type=EntityType.PERSON,
                                source=officer.source,
                                entity=officer,
                                matched_query=officer.name,
                            ),
                            target_entity=SearchResult(
                                entity_type=EntityType.COMPANY,
                                source=company.source,
                                entity=company,
                                matched_query=company.company_name,
                            ),
                            link_type=(
                                "director_of" if officer.role == "director" else officer.role
                            ),
                            confidence=min(1.0, max(0.0, confidence)),
                            evidence=evidence,
                        )
                    )

        return links

    def find_company_contract_links(
        self,
        companies: list[Company],
        contracts: list[Contract],
    ) -> list[EntityLink]:
        """Find links between companies and government contracts."""
        links: list[EntityLink] = []

        for company in companies:
            for contract in contracts:
                confidence = 0.0
                evidence: list[str] = []
                supplier_sim = 0.0
                buyer_sim = 0.0

                if contract.supplier_name:
                    supplier_sim = self._name_similarity(
                        company.company_name,
                        contract.supplier_name,
                    )
                    if supplier_sim > 0.7:
                        confidence = max(confidence, supplier_sim)
                        evidence.append(
                            f"Supplier name match: {company.company_name} ≈ "
                            f"{contract.supplier_name}"
                        )

                if contract.buyer_name:
                    buyer_sim = self._name_similarity(company.company_name, contract.buyer_name)
                    if buyer_sim > 0.7:
                        confidence = max(confidence, buyer_sim * 0.9)
                        evidence.append(
                            f"Buyer name match: {company.company_name} ≈ {contract.buyer_name}"
                        )

                if confidence >= self.min_confidence:
                    link_type = (
                        "contract_buyer" if buyer_sim > supplier_sim else "contract_supplier"
                    )
                    links.append(
                        EntityLink(
                            source_entity=SearchResult(
                                entity_type=EntityType.COMPANY,
                                source=company.source,
                                entity=company,
                                matched_query=company.company_name,
                            ),
                            target_entity=SearchResult(
                                entity_type=EntityType.CONTRACT,
                                source=contract.source,
                                entity=contract,
                                matched_query=contract.title,
                            ),
                            link_type=link_type,
                            confidence=min(1.0, max(0.0, confidence)),
                            evidence=evidence,
                        )
                    )

        return links

    def find_person_legal_links(
        self,
        officers: list[Officer],
        cases: list[LegalCase],
    ) -> list[EntityLink]:
        """Find links between people and legal cases."""
        links: list[EntityLink] = []

        for officer in officers:
            for case in cases:
                confidence = 0.0
                evidence: list[str] = []

                for party in case.parties:
                    name_sim = self._name_similarity(officer.name, party)
                    if name_sim > 0.8:
                        confidence = max(confidence, name_sim)
                        evidence.append(f"Party name match: {officer.name} ≈ {party}")

                name_sim = self._name_similarity(officer.name, case.case_name)
                if name_sim > 0.5 and officer.name:
                    parts = officer.name.split()
                    surname = parts[-1] if parts else ""
                    if surname and surname.upper() in case.case_name.upper():
                        confidence = max(confidence, 0.75)
                        evidence.append(f"Name appears in case: {case.case_name}")

                if confidence >= self.min_confidence:
                    links.append(
                        EntityLink(
                            source_entity=SearchResult(
                                entity_type=EntityType.PERSON,
                                source=officer.source,
                                entity=officer,
                                matched_query=officer.name,
                            ),
                            target_entity=SearchResult(
                                entity_type=EntityType.LEGAL_CASE,
                                source=case.source,
                                entity=case,
                                matched_query=case.case_name,
                            ),
                            link_type="party_in_case",
                            confidence=min(1.0, max(0.0, confidence)),
                            evidence=evidence,
                        )
                    )

        return links

    def find_company_legal_links(
        self,
        companies: list[Company],
        cases: list[LegalCase],
    ) -> list[EntityLink]:
        """Find links between companies and legal cases."""
        links: list[EntityLink] = []

        for company in companies:
            for case in cases:
                confidence = 0.0
                evidence: list[str] = []

                for party in case.parties:
                    name_sim = self._name_similarity(company.company_name, party)
                    if name_sim > 0.7:
                        confidence = max(confidence, name_sim)
                        evidence.append(f"Party name match: {company.company_name} ≈ {party}")

                name_sim = self._name_similarity(company.company_name, case.case_name)
                if name_sim > 0.5:
                    confidence = max(confidence, name_sim * 0.9)
                    evidence.append(f"Name in case title: {case.case_name}")

                if confidence >= self.min_confidence:
                    links.append(
                        EntityLink(
                            source_entity=SearchResult(
                                entity_type=EntityType.COMPANY,
                                source=company.source,
                                entity=company,
                                matched_query=company.company_name,
                            ),
                            target_entity=SearchResult(
                                entity_type=EntityType.LEGAL_CASE,
                                source=case.source,
                                entity=case,
                                matched_query=case.case_name,
                            ),
                            link_type="party_in_case",
                            confidence=min(1.0, max(0.0, confidence)),
                            evidence=evidence,
                        )
                    )

        return links

    def build_profile(
        self,
        name: str,
        companies: list[Company],
        officers: list[Officer],
        legal_cases: list[LegalCase],
        contracts: list[Contract],
        vehicles: list[Vehicle],
    ) -> EntityProfile:
        """Build a unified profile from search results."""
        if officers and not companies:
            entity_type = EntityType.PERSON
        elif companies:
            entity_type = EntityType.COMPANY
        else:
            entity_type = EntityType.PERSON

        sources: set[str] = set()
        for company in companies:
            sources.add(company.source)
        for officer in officers:
            sources.add(officer.source)
        for case in legal_cases:
            sources.add(case.source)
        for contract in contracts:
            sources.add(contract.source)
        for vehicle in vehicles:
            sources.add(vehicle.source)

        addresses: list[Address] = []
        for company in companies:
            if company.registered_office_address:
                addresses.append(company.registered_office_address)
        for officer in officers:
            if officer.address:
                addresses.append(officer.address)

        links: list[EntityLink] = []
        links.extend(self.find_person_company_links(officers, companies))
        links.extend(self.find_company_contract_links(companies, contracts))
        links.extend(self.find_person_legal_links(officers, legal_cases))
        links.extend(self.find_company_legal_links(companies, legal_cases))
        links.sort(key=lambda item: item.confidence, reverse=True)

        return EntityProfile(
            primary_name=name,
            entity_type=entity_type,
            sources=sorted(sources),
            companies=companies,
            officers=officers,
            legal_cases=legal_cases,
            contracts=contracts,
            vehicles=vehicles,
            addresses=addresses,
            links=links,
        )

    def correlate_results(self, results: list[SearchResult]) -> list[EntityLink]:
        """Find all correlations between a list of search results."""
        companies = [r.entity for r in results if isinstance(r.entity, Company)]
        officers = [r.entity for r in results if isinstance(r.entity, Officer)]
        legal_cases = [r.entity for r in results if isinstance(r.entity, LegalCase)]
        contracts = [r.entity for r in results if isinstance(r.entity, Contract)]

        links: list[EntityLink] = []
        links.extend(self.find_person_company_links(officers, companies))
        links.extend(self.find_company_contract_links(companies, contracts))
        links.extend(self.find_person_legal_links(officers, legal_cases))
        links.extend(self.find_company_legal_links(companies, legal_cases))
        links.sort(key=lambda item: item.confidence, reverse=True)
        return links
