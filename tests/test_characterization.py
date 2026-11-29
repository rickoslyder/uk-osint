"""Characterization tests pinning existing parser, correlator, exporter, and web behavior.

Written BEFORE refactoring to establish a behavioral baseline across all 17 UK gov sources.
"""

import xml.etree.ElementTree as ET
from datetime import date, datetime

from fastapi.testclient import TestClient

from uk_osint_nexus.api.charity_commission import CharityCommissionClient
from uk_osint_nexus.api.companies_house import CompaniesHouseClient
from uk_osint_nexus.api.companies_house_extended import CompaniesHouseExtendedClient
from uk_osint_nexus.api.contracts_finder import ContractsFinderClient
from uk_osint_nexus.api.cqc import CQCClient
from uk_osint_nexus.api.dvla_vehicle import DVLAVehicleClient
from uk_osint_nexus.api.electoral_commission import ElectoralCommissionClient
from uk_osint_nexus.api.fca_register import FCARegisterClient
from uk_osint_nexus.api.food_standards import FoodStandardsClient
from uk_osint_nexus.api.gazette import GazetteClient
from uk_osint_nexus.api.insolvency_service import InsolvencyServiceClient
from uk_osint_nexus.api.land_registry import LandRegistryClient
from uk_osint_nexus.api.mot_history import MOTHistoryClient
from uk_osint_nexus.api.police_data import PoliceDataClient
from uk_osint_nexus.api.uk_sanctions import UKSanctionsClient
from uk_osint_nexus.core.correlator import EntityCorrelator
from uk_osint_nexus.core.search import DataSources, UnifiedSearchResult
from uk_osint_nexus.export.exporter import Exporter, ExportFormat
from uk_osint_nexus.models.entities import Address, Company, Contract, LegalCase, Officer, Vehicle
from uk_osint_nexus.scrapers.bailii import BAILIIScraper
from uk_osint_nexus.web.server import app


def test_companies_house_parsers():
    client = CompaniesHouseClient(api_key="test-key")
    company = client._parse_company(
        {
            "company_number": "00000006",
            "title": "MARINE AND GENERAL MUTUAL LIFE ASSURANCE SOCIETY",
            "company_status": "active",
            "company_type": "ltd",
            "date_of_creation": "1852-07-01",
            "address": {
                "address_line_1": "10 Fleet Street",
                "locality": "London",
                "postal_code": "EC4Y 1AA",
            },
            "sic_codes": ["65110"],
        }
    )
    assert company.company_number == "00000006"
    assert company.company_name == "MARINE AND GENERAL MUTUAL LIFE ASSURANCE SOCIETY"
    assert company.is_active is True
    assert company.company_type == "ltd"
    assert company.date_of_creation == date(1852, 7, 1)
    assert company.registered_office_address is not None
    assert company.registered_office_address.postal_code == "EC4Y 1AA"

    officer = client._parse_officer(
        {
            "name": "SMITH, Jane",
            "officer_role": "director",
            "appointed_on": "2020-01-15",
            "links": {"officer": {"appointments": "/officers/abc123/appointments"}},
            "appointed_to": {
                "company_number": "00000006",
                "company_name": "ACME LTD",
            },
        }
    )
    assert officer.officer_id == "abc123"
    assert officer.is_active is True
    assert officer.company_number == "00000006"
    assert officer.company_name == "ACME LTD"


def test_companies_house_extended_parsers():
    client = CompaniesHouseExtendedClient(api_key="test-key")
    disq = client._parse_disqualified_director(
        {
            "title": "DOE, John",
            "forename": "John",
            "surname": "Doe",
            "nationality": "British",
            "disqualifications": [
                {
                    "disqualified_from": "2021-03-01",
                    "disqualified_until": "2026-03-01",
                    "company_names": ["FAILCO LTD"],
                    "reason": {
                        "description_identifier": "unfit-conduct",
                        "act": "company-directors-disqualification-act-1986",
                    },
                }
            ],
        }
    )
    assert disq.name == "DOE, John"
    assert disq.disqualified_from == date(2021, 3, 1)
    assert disq.company_names == ["FAILCO LTD"]
    assert disq.reason == "unfit-conduct"

    psc = client._parse_psc(
        {
            "name": "Jane Smith",
            "natures_of_control": ["ownership-of-shares-75-to-100-percent"],
            "notified_on": "2019-06-01",
            "kind": "individual-person-with-significant-control",
        },
        "00000006",
    )
    assert psc.company_number == "00000006"
    assert psc.notified_on == date(2019, 6, 1)


def test_mot_and_dvla_parsers():
    mot = MOTHistoryClient(api_key="k")
    v = mot._parse_vehicle(
        {
            "registration": "ab12cde",
            "make": "FORD",
            "model": "FOCUS",
            "primaryColour": "Blue",
            "fuelType": "Petrol",
            "manufactureYear": "2018",
            "firstUsedDate": "2018.04.01",
            "motTests": [
                {
                    "completedDate": "2024.04.01",
                    "expiryDate": "2025.04.01",
                    "odometerValue": "45000",
                    "odometerUnit": "mi",
                    "testResult": "PASSED",
                    "defects": [{"type": "ADVISORY", "text": "Tyre worn", "dangerous": False}],
                }
            ],
        }
    )
    assert v.registration_number == "AB12CDE"
    assert v.mot_status == "PASSED"
    assert v.mot_expiry_date == date(2025, 4, 1)
    assert v.year_of_manufacture == 2018

    dvla = DVLAVehicleClient(api_key="k")
    dv = dvla._parse_vehicle(
        {
            "registrationNumber": "ab12cde",
            "make": "FORD",
            "taxStatus": "Taxed",
            "taxDueDate": "2025-11-01",
            "motStatus": "Valid",
            "motExpiryDate": "2025-04-01",
            "yearOfManufacture": 2018,
            "engineCapacity": 1498,
        }
    )
    assert dv.registration_number == "AB12CDE"
    assert dv.tax_status == "Taxed"
    assert dv.tax_due_date == date(2025, 11, 1)


def test_contracts_charity_fca_electoral_parsers():
    cf = ContractsFinderClient()
    contract = cf._parse_contract(
        {"id": "notice-1", "publishedDate": "2024-05-01T10:00:00Z", "status": "awarded"},
        [
            {
                "ocid": "ocds-1",
                "buyer": {"name": "Cabinet Office", "id": "CO-1"},
                "tender": {
                    "title": "Cloud Hosting",
                    "description": "Gov cloud infrastructure",
                    "value": {"amount": 500000, "currency": "GBP"},
                    "status": "complete",
                    "items": [{"classification": {"scheme": "CPV", "id": "72000000"}}],
                },
                "awards": [
                    {
                        "value": {"amount": 480000},
                        "date": "2024-06-01T12:00:00Z",
                        "suppliers": [{"name": "Acme Tech Ltd"}],
                    }
                ],
            }
        ],
    )
    assert contract.notice_id == "notice-1"
    assert contract.buyer_name == "Cabinet Office"
    assert contract.supplier_name == "Acme Tech Ltd"
    assert contract.awarded_value == 480000
    assert contract.cpv_codes == ["72000000"]

    cc = CharityCommissionClient()
    charity = cc._parse_charity(
        {
            "reg_charity_number": 123456,
            "charity_name": "Test Relief Trust",
            "reg_status": "Registered",
            "date_of_registration": "2010-05-12T00:00:00",
            "line1": "1 High St",
            "postcode": "SW1A 1AA",
            "latest_income": 250000.0,
        }
    )
    assert charity.charity_number == 123456
    assert charity.date_of_registration == date(2010, 5, 12)
    assert charity.address == "1 High St, SW1A 1AA"

    fca = FCARegisterClient()
    firm = fca._parse_firm(
        {
            "FRN": "122702",
            "Organisation Name": "Barclays Bank UK PLC",
            "Status": "Authorised",
            "Status Effective Date": "2018-04-01",
            "Companies House Number": "09740322",
        }
    )
    assert firm.firm_reference_number == "122702"
    assert firm.firm_name == "Barclays Bank UK PLC"
    assert firm.company_number == "09740322"

    ec = ElectoralCommissionClient()
    donation = ec._parse_donation(
        {
            "ECRef": "C0123456",
            "RegulatedEntityName": "Example Party",
            "DonorName": "Acme Corp",
            "Value": "25000",
            "DonationType": "Cash",
            "AcceptedDate": "15/03/2024",
        }
    )
    assert donation.amount == 25000.0
    assert donation.accepted_date == date(2024, 3, 15)


def test_police_insolvency_land_sanctions_food_gazette_cqc_bailii_parsers():
    police = PoliceDataClient()
    crime = police._parse_crime(
        {
            "id": "999001",
            "category": "burglary",
            "month": "2024-02",
            "location": {
                "latitude": "51.5010",
                "longitude": "-0.1416",
                "street": {"name": "On or near Downing Street"},
            },
            "outcome_status": {"category": "Under investigation", "date": "2024-03"},
        }
    )
    assert crime.category == "burglary"
    assert crime.street_name == "On or near Downing Street"

    insolvency = InsolvencyServiceClient()
    rec = insolvency._parse_record(
        {
            "surname": "DOE",
            "forenames": "John",
            "type": "Bankruptcy",
            "status": "Current",
            "start_date": "10/02/2023",
        }
    )
    assert rec.surname == "DOE"
    assert rec.start_date == date(2023, 2, 10)

    lr = LandRegistryClient()
    tx = lr._parse_transaction(
        {
            "transactionId": {"value": "tx-1"},
            "pricePaid": {"value": "450000"},
            "transactionDate": {"value": "2023-08-20"},
            "propertyType": {"value": "http://landregistry.data.gov.uk/def/common/T"},
            "estateType": {"value": "http://landregistry.data.gov.uk/def/common/F"},
            "newBuild": {"value": "N"},
            "paon": {"value": "10"},
            "street": {"value": "DOWNING STREET"},
            "town": {"value": "LONDON"},
            "postcode": {"value": "SW1A 2AA"},
        }
    )
    assert tx.price == 450000
    assert tx.property_type_name == "Terraced"
    assert tx.tenure_name == "Freehold"
    assert tx.full_address == "10, DOWNING STREET, LONDON, SW1A 2AA"

    sanctions = UKSanctionsClient()
    xml_el = ET.fromstring(
        """
        <Target GroupId="G1">
          <Regime>Russia</Regime>
          <Individual>
            <Name>
              <NamePart NamePartType="Forename">Ivan</NamePart>
              <NamePart NamePartType="Surname">Petrov</NamePart>
            </Name>
            <DOB>1970-01-01</DOB>
            <Nationality>Russian</Nationality>
          </Individual>
        </Target>
        """
    )
    ent = sanctions._parse_entity_from_xml(xml_el, {})
    assert ent is not None
    assert ent.name == "Ivan Petrov"
    assert ent.regime == "Russia"

    fsa = FoodStandardsClient()
    est = fsa._parse_establishment(
        {
            "FHRSID": 42,
            "BusinessName": "Corner Cafe",
            "RatingValue": "5",
            "RatingDate": "2024-01-10T00:00:00",
            "PostCode": "SW1A 1AA",
            "scores": {"Hygiene": 0, "Structural": 5, "ConfidenceInManagement": 0},
            "geocode": {"latitude": "51.5", "longitude": "-0.1"},
        }
    )
    assert est.business_name == "Corner Cafe"
    assert est.rating_value == "5"
    assert est.hygiene_score == 0

    gazette = GazetteClient()
    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>https://www.thegazette.co.uk/notice/12345</id>
        <title>Winding-up Petition: ACME LTD</title>
        <published>2024-03-10T09:00:00Z</published>
        <link href="https://www.thegazette.co.uk/notice/12345" type="text/html"/>
        <category term="2903" scheme="notice-type"/>
      </entry>
    </feed>"""
    notices = gazette._parse_atom_feed(atom_xml)
    assert len(notices) == 1
    assert notices[0].title == "Winding-up Petition: ACME LTD"
    assert notices[0].notice_code == "2903"

    cqc = CQCClient()
    loc = cqc._parse_location(
        {
            "locationId": "1-100001",
            "name": "St Jude Care Home",
            "providerName": "Care Group Ltd",
            "postalCode": "SW1A 1AA",
            "currentRatings": {
                "overall": {"rating": "Good", "reportDate": "2023-11-15"},
                "keyQuestionRatings": [{"name": "Safe", "rating": "Good"}],
            },
        }
    )
    assert loc.location_id == "1-100001"
    assert loc.overall_rating == "Good"
    assert loc.safe_rating == "Good"

    bailii = BAILIIScraper()
    cases = bailii._parse_search_results(
        """
        <html><body>
          <ol>
            <li><a href="/uk/cases/UKSC/2024/1.html">[2024] UKSC 1 - Acme Ltd v Regulator</a></li>
          </ol>
        </body></html>
        """
    )
    assert len(cases) == 1
    assert cases[0].neutral_citation == "[2024] UKSC 1"
    assert cases[0].court == "UK Supreme Court"


def test_correlator_company_contract_and_exporter_baseline():
    correlator = EntityCorrelator(min_confidence=0.7)
    company = Company(
        company_number="01234567",
        company_name="Acme Technology Limited",
        company_status="active",
        registered_office_address=Address(postal_code="SW1A 1AA"),
    )
    contract = Contract(
        notice_id="N-1",
        title="Platform Build",
        buyer_name="Home Office",
        supplier_name="Acme Technology Ltd",
        awarded_value=100000.0,
    )
    links = correlator.find_company_contract_links([company], [contract])
    assert len(links) == 1
    assert links[0].link_type == "contract_supplier"
    assert links[0].confidence == 1.0

    result = UnifiedSearchResult(
        query="Acme",
        timestamp=datetime(2024, 1, 1, 12, 0, 0),
        companies=[company],
        officers=[Officer(name="Jane Smith", role="director", company_number="01234567")],
        vehicles=[Vehicle(registration_number="AB12CDE", make="FORD", mot_status="PASSED")],
        legal_cases=[LegalCase(case_name="Acme v Regulator", court="UKSC")],
        contracts=[contract],
    )
    exporter = Exporter()
    assert '"query": "Acme"' in exporter.export_search_result(result, ExportFormat.JSON)
    assert "=== COMPANIES ===" in exporter.export_search_result(result, ExportFormat.CSV)
    md_out = exporter.export_search_result(result, ExportFormat.MARKDOWN)
    html_out = exporter.export_search_result(result, ExportFormat.HTML)
    assert "# OSINT Search Report: Acme" in md_out
    assert "<h1>OSINT Search Report</h1>" in html_out


def test_web_health_and_validation_baseline():
    assert DataSources.COMPANIES_HOUSE in DataSources.ALL
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"
