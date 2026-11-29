"""Export search results and entity profiles to JSON, CSV, Markdown, and safe HTML."""

import csv
import json
from enum import Enum
from html import escape as html_escape
from io import StringIO
from pathlib import Path
from typing import Any, Optional

from ..core.correlator import EntityProfile
from ..core.search import UnifiedSearchResult


class ExportFormat(str, Enum):
    """Supported export formats."""

    JSON = "json"
    CSV = "csv"
    MARKDOWN = "markdown"
    HTML = "html"


def _esc(value: object) -> str:
    """HTML-escape any value safely."""
    if value is None:
        return ""
    return html_escape(str(value), quote=True)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: object) -> str:
    """Prefix values that could trigger spreadsheet formula execution with a single quote."""
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""
    stripped = text.lstrip()
    if text[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in _CSV_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def _safe_http_url(url: Optional[str]) -> Optional[str]:
    """Allow only http(s) URLs in exported HTML hyperlinks (case-insensitive scheme)."""
    if not url:
        return None
    stripped = url.strip()
    if stripped.lower().startswith(("https://", "http://")):
        return stripped
    return None


def _dump_models(items: list[Any]) -> list[dict[str, Any]]:
    return [item.model_dump(mode="json") for item in items]


class Exporter:
    """Export OSINT data to JSON, CSV, Markdown, and HTML."""

    def export_search_result(
        self,
        result: UnifiedSearchResult,
        format: ExportFormat = ExportFormat.JSON,
        output_path: Optional[Path] = None,
    ) -> str:
        """Export a unified search result."""
        if format == ExportFormat.JSON:
            output = self._to_json(result)
        elif format == ExportFormat.CSV:
            output = self._to_csv(result)
        elif format == ExportFormat.MARKDOWN:
            output = self._to_markdown(result)
        elif format == ExportFormat.HTML:
            output = self._to_html(result)
        else:
            raise ValueError(f"Unsupported format: {format}")

        if output_path:
            output_path.write_text(output, encoding="utf-8")

        return output

    def export_profile(
        self,
        profile: EntityProfile,
        format: ExportFormat = ExportFormat.JSON,
        output_path: Optional[Path] = None,
    ) -> str:
        """Export an entity profile."""
        if format == ExportFormat.JSON:
            output = self._profile_to_json(profile)
        elif format == ExportFormat.MARKDOWN:
            output = self._profile_to_markdown(profile)
        elif format == ExportFormat.HTML:
            output = self._profile_to_html(profile)
        else:
            raise ValueError(f"Unsupported format for profiles: {format}")

        if output_path:
            output_path.write_text(output, encoding="utf-8")

        return output

    def _to_json(self, result: UnifiedSearchResult) -> str:
        """Convert search result (all 18 entity collections) to JSON."""
        data = {
            "query": result.query,
            "query_kind": result.query_kind.value,
            "search_status": result.search_status.value,
            "timestamp": result.timestamp.isoformat(),
            "total_results": result.total_results,
            "companies": _dump_models(result.companies),
            "officers": _dump_models(result.officers),
            "vehicles": _dump_models(result.vehicles),
            "legal_cases": _dump_models(result.legal_cases),
            "contracts": _dump_models(result.contracts),
            "charities": _dump_models(result.charities),
            "fca_firms": _dump_models(result.fca_firms),
            "fca_individuals": _dump_models(result.fca_individuals),
            "donations": _dump_models(result.donations),
            "crimes": _dump_models(result.crimes),
            "insolvency_records": _dump_models(result.insolvency_records),
            "disqualified_directors": _dump_models(result.disqualified_directors),
            "psc_records": _dump_models(result.psc_records),
            "property_transactions": _dump_models(result.property_transactions),
            "sanctioned_entities": _dump_models(result.sanctioned_entities),
            "food_establishments": _dump_models(result.food_establishments),
            "gazette_notices": _dump_models(result.gazette_notices),
            "cqc_locations": _dump_models(result.cqc_locations),
            "source_outcomes": [o.to_dict() for o in result.source_outcomes],
            "errors": result.errors,
        }
        return json.dumps(data, indent=2, default=str)

    def _to_csv(self, result: UnifiedSearchResult) -> str:
        """Convert all populated search result sections to flattened CSV."""
        output = StringIO()
        writer = csv.writer(output)

        def write_section(title: str, headers: list[str], rows: list[list[Any]]) -> None:
            if not rows:
                return
            output.write(f"=== {title} ===\n")
            writer.writerow([_csv_safe(h) for h in headers])
            writer.writerows([[_csv_safe(cell) for cell in row] for row in rows])
            output.write("\n")

        write_section(
            "COMPANIES",
            [
                "company_number",
                "company_name",
                "status",
                "type",
                "date_of_creation",
                "sic_codes",
                "address",
            ],
            [
                [
                    comp.company_number,
                    comp.company_name,
                    comp.company_status,
                    comp.company_type,
                    comp.date_of_creation,
                    ";".join(comp.sic_codes),
                    str(comp.registered_office_address) if comp.registered_office_address else "",
                ]
                for comp in result.companies
            ],
        )
        write_section(
            "OFFICERS",
            [
                "name",
                "role",
                "company_name",
                "company_number",
                "appointed_on",
                "resigned_on",
                "nationality",
            ],
            [
                [
                    off.name,
                    off.role,
                    off.company_name,
                    off.company_number,
                    off.appointed_on,
                    off.resigned_on,
                    off.nationality,
                ]
                for off in result.officers
            ],
        )
        write_section(
            "VEHICLES",
            [
                "registration",
                "make",
                "model",
                "colour",
                "fuel_type",
                "year",
                "mot_status",
                "mot_expiry",
            ],
            [
                [
                    veh.registration_number,
                    veh.make,
                    getattr(veh, "model", None),
                    veh.colour,
                    veh.fuel_type,
                    veh.year_of_manufacture,
                    veh.mot_status,
                    veh.mot_expiry_date,
                ]
                for veh in result.vehicles
            ],
        )
        write_section(
            "LEGAL CASES",
            ["citation", "case_name", "court", "date", "url"],
            [
                [
                    case.neutral_citation,
                    case.case_name,
                    case.court,
                    case.date_judgment,
                    case.full_text_url,
                ]
                for case in result.legal_cases
            ],
        )
        write_section(
            "CONTRACTS",
            ["notice_id", "title", "buyer", "supplier", "value", "status", "published_date"],
            [
                [
                    contract.notice_id,
                    contract.title,
                    contract.buyer_name,
                    contract.supplier_name,
                    contract.awarded_value or contract.value_high,
                    contract.status,
                    contract.published_date,
                ]
                for contract in result.contracts
            ],
        )
        write_section(
            "CHARITIES",
            ["charity_number", "charity_name", "status", "date_of_registration", "income"],
            [
                [
                    ch.charity_number,
                    ch.charity_name,
                    ch.charity_status,
                    ch.date_of_registration,
                    ch.income,
                ]
                for ch in result.charities
            ],
        )
        write_section(
            "FCA FIRMS",
            ["frn", "firm_name", "status", "firm_type", "company_number"],
            [
                [f.firm_reference_number, f.firm_name, f.status, f.firm_type, f.company_number]
                for f in result.fca_firms
            ],
        )
        write_section(
            "FCA INDIVIDUALS",
            ["irn", "name", "status", "firm_name"],
            [
                [ind.individual_reference_number, ind.name, ind.status, ind.firm_name]
                for ind in result.fca_individuals
            ],
        )
        write_section(
            "DONATIONS",
            ["donor_name", "recipient_name", "amount", "donation_type", "accepted_date"],
            [
                [d.donor_name, d.recipient_name, d.amount, d.donation_type, d.accepted_date]
                for d in result.donations
            ],
        )
        write_section(
            "CRIMES",
            ["category", "street_name", "month", "outcome_status"],
            [[cr.category, cr.street_name, cr.month, cr.outcome_status] for cr in result.crimes],
        )
        write_section(
            "INSOLVENCY RECORDS",
            ["surname", "forenames", "case_type", "status", "start_date"],
            [
                [r.surname, r.forenames, r.case_type, r.status, r.start_date]
                for r in result.insolvency_records
            ],
        )
        write_section(
            "DISQUALIFIED DIRECTORS",
            ["name", "disqualified_from", "disqualified_until", "reason", "companies"],
            [
                [
                    d.name,
                    d.disqualified_from,
                    d.disqualified_until,
                    d.reason,
                    ";".join(d.company_names),
                ]
                for d in result.disqualified_directors
            ],
        )
        write_section(
            "PSC RECORDS",
            ["company_number", "name", "kind", "notified_on", "natures_of_control"],
            [
                [
                    p.company_number,
                    p.name,
                    p.kind,
                    p.notified_on,
                    ";".join(p.natures_of_control),
                ]
                for p in result.psc_records
            ],
        )
        write_section(
            "PROPERTY TRANSACTIONS",
            ["full_address", "price", "property_type_name", "tenure_name", "transaction_date"],
            [
                [
                    tx.full_address,
                    tx.price,
                    tx.property_type_name,
                    tx.tenure_name,
                    tx.transaction_date,
                ]
                for tx in result.property_transactions
            ],
        )
        write_section(
            "SANCTIONED ENTITIES",
            ["name", "entity_type", "regime", "nationality", "aliases"],
            [
                [s.name, s.entity_type, s.regime, s.nationality, ";".join(s.aliases)]
                for s in result.sanctioned_entities
            ],
        )
        write_section(
            "FOOD ESTABLISHMENTS",
            ["business_name", "rating_value", "postcode", "rating_date"],
            [
                [e.business_name, e.rating_value, e.postcode, e.rating_date]
                for e in result.food_establishments
            ],
        )
        write_section(
            "GAZETTE NOTICES",
            ["title", "notice_type", "publication_date", "notice_url"],
            [
                [g.title, g.notice_type, g.publication_date, g.notice_url]
                for g in result.gazette_notices
            ],
        )
        write_section(
            "CQC LOCATIONS",
            ["name", "provider_name", "overall_rating", "postcode", "report_date"],
            [
                [loc.name, loc.provider_name, loc.overall_rating, loc.postcode, loc.report_date]
                for loc in result.cqc_locations
            ],
        )

        return output.getvalue()

    def _to_markdown(self, result: UnifiedSearchResult) -> str:
        """Convert search result to Markdown."""
        lines = [
            f"# OSINT Search Report: {result.query}",
            "",
            f"**Generated:** {result.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}",
            f"**Status:** {result.search_status.value}",
            f"**Total Results:** {result.total_results}",
            "",
        ]

        def add_table(heading: str, headers: list[str], rows: list[list[str]]) -> None:
            if not rows:
                return
            lines.append(f"## {heading}")
            lines.append("")
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("|" + "|".join("-" * (len(h) + 2) for h in headers) + "|")
            for row in rows:
                safe_cells = [
                    cell.replace("|", "\\|").replace("\r", " ").replace("\n", " ") for cell in row
                ]
                lines.append("| " + " | ".join(safe_cells) + " |")
            lines.append("")

        add_table(
            "Companies",
            ["Number", "Name", "Status", "Type", "Created"],
            [
                [
                    comp.company_number,
                    comp.company_name,
                    comp.company_status or "-",
                    comp.company_type or "-",
                    str(comp.date_of_creation or "-"),
                ]
                for comp in result.companies
            ],
        )
        add_table(
            "Officers/Directors",
            ["Name", "Role", "Company", "Appointed", "Status"],
            [
                [
                    off.name,
                    off.role,
                    off.company_name or "-",
                    str(off.appointed_on or "-"),
                    "Active" if off.is_active else "Resigned",
                ]
                for off in result.officers
            ],
        )
        add_table(
            "Vehicles",
            ["Registration", "Make", "Model", "Colour", "MOT Status", "MOT Expiry"],
            [
                [
                    veh.registration_number,
                    veh.make or "-",
                    getattr(veh, "model", None) or "-",
                    veh.colour or "-",
                    veh.mot_status or "-",
                    str(veh.mot_expiry_date or "-"),
                ]
                for veh in result.vehicles
            ],
        )
        add_table(
            "Legal Cases",
            ["Citation", "Case Name", "Court", "Date"],
            [
                [
                    case.neutral_citation or "-",
                    (case.case_name[:50] + "...") if len(case.case_name) > 50 else case.case_name,
                    case.court or "-",
                    str(case.date_judgment or "-"),
                ]
                for case in result.legal_cases
            ],
        )
        add_table(
            "Government Contracts",
            ["Title", "Buyer", "Supplier", "Value", "Status"],
            [
                [
                    (contract.title[:40] + "...") if len(contract.title) > 40 else contract.title,
                    contract.buyer_name or "-",
                    contract.supplier_name or "-",
                    f"£{contract.awarded_value:,.0f}" if contract.awarded_value else "-",
                    contract.status or "-",
                ]
                for contract in result.contracts
            ],
        )
        add_table(
            "Charities",
            ["Number", "Name", "Status", "Registered"],
            [
                [
                    str(ch.charity_number),
                    ch.charity_name,
                    ch.charity_status or "-",
                    str(ch.date_of_registration or "-"),
                ]
                for ch in result.charities
            ],
        )
        add_table(
            "FCA Firms",
            ["FRN", "Name", "Status", "Type"],
            [
                [f.firm_reference_number, f.firm_name, f.status or "-", f.firm_type or "-"]
                for f in result.fca_firms
            ],
        )
        add_table(
            "FCA Individuals",
            ["IRN", "Name", "Status", "Firm"],
            [
                [
                    ind.individual_reference_number,
                    ind.name,
                    ind.status or "-",
                    ind.firm_name or "-",
                ]
                for ind in result.fca_individuals
            ],
        )
        add_table(
            "Political Donations",
            ["Donor", "Recipient", "Amount", "Date"],
            [
                [
                    d.donor_name,
                    d.recipient_name,
                    f"£{d.amount:,.0f}",
                    str(d.accepted_date or d.received_date or "-"),
                ]
                for d in result.donations
            ],
        )
        add_table(
            "Insolvency Records",
            ["Name", "Type", "Status", "Start Date"],
            [
                [
                    f"{r.forenames or ''} {r.surname}".strip(),
                    r.case_type,
                    r.status or "-",
                    str(r.start_date or "-"),
                ]
                for r in result.insolvency_records
            ],
        )
        add_table(
            "Disqualified Directors",
            ["Name", "From", "Until", "Reason"],
            [
                [
                    d.name,
                    str(d.disqualified_from or "-"),
                    str(d.disqualified_until or "-"),
                    d.reason or "-",
                ]
                for d in result.disqualified_directors
            ],
        )
        add_table(
            "Persons with Significant Control (PSC)",
            ["Company", "Name", "Kind", "Notified", "Nature of Control"],
            [
                [
                    p.company_number,
                    p.name,
                    p.kind,
                    str(p.notified_on or "-"),
                    ", ".join(p.natures_of_control) or "-",
                ]
                for p in result.psc_records
            ],
        )
        add_table(
            "Sanctioned Entities",
            ["Name", "Type", "Regime", "Nationality"],
            [
                [s.name, s.entity_type, s.regime or "-", s.nationality or "-"]
                for s in result.sanctioned_entities
            ],
        )
        add_table(
            "Gazette Notices",
            ["Title", "Type", "Published"],
            [
                [g.title, g.notice_type or "-", str(g.publication_date or "-")]
                for g in result.gazette_notices
            ],
        )
        add_table(
            "Property Transactions",
            ["Address", "Price", "Type", "Date"],
            [
                [
                    tx.full_address or "-",
                    f"£{tx.price:,}",
                    tx.property_type_name or "-",
                    str(tx.transaction_date or "-"),
                ]
                for tx in result.property_transactions
            ],
        )
        add_table(
            "Food Establishments",
            ["Name", "Rating", "Postcode", "Inspected"],
            [
                [
                    e.business_name,
                    e.rating_value or "-",
                    e.postcode or "-",
                    str(e.rating_date or "-"),
                ]
                for e in result.food_establishments
            ],
        )
        add_table(
            "CQC Locations",
            ["Name", "Provider", "Rating", "Postcode"],
            [
                [
                    loc.name,
                    loc.provider_name or "-",
                    loc.overall_rating or "-",
                    loc.postcode or "-",
                ]
                for loc in result.cqc_locations
            ],
        )
        add_table(
            "Crimes",
            ["Category", "Street", "Month", "Outcome"],
            [
                [cr.category, cr.street_name or "-", cr.month, cr.outcome_status or "-"]
                for cr in result.crimes
            ],
        )

        if result.errors:
            lines.extend(["## Errors", ""])
            for source, error in result.errors.items():
                lines.append(f"- **{source}**: {error}")
            lines.append("")

        return "\n".join(lines)

    def _to_html(self, result: UnifiedSearchResult) -> str:
        """Convert search result to XSS-safe HTML report."""
        parts: list[str] = [
            f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>OSINT Report: {_esc(result.query)}</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 40px; background: #f5f5f5; }}
        .container {{
            max-width: 1200px; margin: 0 auto; background: white;
            padding: 30px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }}
        h1 {{ color: #1a365d; border-bottom: 3px solid #3182ce; padding-bottom: 10px; }}
        h2 {{ color: #2d3748; margin-top: 30px; }}
        table {{ width: 100%; border-collapse: collapse; margin: 15px 0; }}
        th {{ background: #3182ce; color: white; padding: 12px; text-align: left; }}
        td {{ padding: 10px; border-bottom: 1px solid #e2e8f0; }}
        tr:hover {{ background: #f7fafc; }}
        .meta {{ color: #718096; margin-bottom: 20px; }}
        .status-active {{ color: #38a169; font-weight: bold; }}
        .status-inactive {{ color: #e53e3e; }}
        .error {{
            background: #fff5f5; border-left: 4px solid #e53e3e;
            padding: 10px; margin: 10px 0;
        }}
        .summary {{ background: #ebf8ff; padding: 15px; border-radius: 5px; margin-bottom: 20px; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>OSINT Search Report</h1>
        <div class="meta">
            <strong>Query:</strong> {_esc(result.query)}<br>
            <strong>Status:</strong> {_esc(result.search_status.value)}<br>
            <strong>Generated:</strong> {result.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}
        </div>
        <div class="summary">
            <strong>Total Results:</strong> {result.total_results}
        </div>"""
        ]

        def add_html_table(heading: str, headers: list[str], rows: list[list[str]]) -> None:
            if not rows:
                return
            header_html = "".join(f"<th>{_esc(h)}</th>" for h in headers)
            row_html = "".join("<tr>" + "".join(cells) + "</tr>" for cells in rows)
            parts.append(
                f"\n        <h2>{_esc(heading)}</h2>\n"
                f"        <table>\n            <tr>{header_html}</tr>\n"
                f"            {row_html}\n        </table>\n"
            )

        add_html_table(
            "Companies",
            ["Number", "Name", "Status", "Type", "Created"],
            [
                [
                    f"<td>{_esc(comp.company_number)}</td>",
                    f"<td>{_esc(comp.company_name)}</td>",
                    f'<td class="{"status-active" if comp.is_active else "status-inactive"}">'
                    f"{_esc(comp.company_status or '-')}</td>",
                    f"<td>{_esc(comp.company_type or '-')}</td>",
                    f"<td>{_esc(comp.date_of_creation or '-')}</td>",
                ]
                for comp in result.companies
            ],
        )
        add_html_table(
            "Officers/Directors",
            ["Name", "Role", "Company", "Appointed", "Status"],
            [
                [
                    f"<td>{_esc(off.name)}</td>",
                    f"<td>{_esc(off.role)}</td>",
                    f"<td>{_esc(off.company_name or '-')}</td>",
                    f"<td>{_esc(off.appointed_on or '-')}</td>",
                    f'<td class="{"status-active" if off.is_active else "status-inactive"}">'
                    f'{"Active" if off.is_active else "Resigned"}</td>',
                ]
                for off in result.officers
            ],
        )
        def truncate(text: str, limit: int) -> str:
            return f"{text[:limit]}..." if len(text) > limit else text

        def mot_cell(status: Optional[str]) -> str:
            cls = "status-active" if status in ("PASSED", "Valid") else "status-inactive"
            return f'<td class="{cls}">{_esc(status or "-")}</td>'

        add_html_table(
            "Vehicles",
            ["Registration", "Make", "Model", "Colour", "MOT Status", "MOT Expiry"],
            [
                [
                    f"<td>{_esc(veh.registration_number)}</td>",
                    f"<td>{_esc(veh.make or '-')}</td>",
                    f"<td>{_esc(getattr(veh, 'model', None) or '-')}</td>",
                    f"<td>{_esc(veh.colour or '-')}</td>",
                    mot_cell(veh.mot_status),
                    f"<td>{_esc(veh.mot_expiry_date or '-')}</td>",
                ]
                for veh in result.vehicles
            ],
        )
        add_html_table(
            "Legal Cases",
            ["Citation", "Case Name", "Court", "Date", "Link"],
            [
                [
                    f"<td>{_esc(case.neutral_citation or '-')}</td>",
                    f"<td>{_esc(truncate(case.case_name, 60))}</td>",
                    f"<td>{_esc(case.court or '-')}</td>",
                    f"<td>{_esc(case.date_judgment or '-')}</td>",
                    (
                        f'<td><a href="{_esc(_safe_http_url(case.full_text_url))}" '
                        f'target="_blank" rel="noopener noreferrer">View</a></td>'
                        if _safe_http_url(case.full_text_url)
                        else "<td>-</td>"
                    ),
                ]
                for case in result.legal_cases
            ],
        )
        add_html_table(
            "Government Contracts",
            ["Title", "Buyer", "Supplier", "Value", "Status"],
            [
                [
                    f"<td>{_esc(truncate(contract.title, 50))}</td>",
                    f"<td>{_esc(contract.buyer_name or '-')}</td>",
                    f"<td>{_esc(contract.supplier_name or '-')}</td>",
                    (
                        f"<td>{_esc(f'£{contract.awarded_value:,.0f}')}</td>"
                        if contract.awarded_value
                        else "<td>-</td>"
                    ),
                    f"<td>{_esc(contract.status or '-')}</td>",
                ]
                for contract in result.contracts
            ],
        )
        add_html_table(
            "Charities",
            ["Number", "Name", "Status", "Registered"],
            [
                [
                    f"<td>{_esc(ch.charity_number)}</td>",
                    f"<td>{_esc(ch.charity_name)}</td>",
                    f"<td>{_esc(ch.charity_status or '-')}</td>",
                    f"<td>{_esc(ch.date_of_registration or '-')}</td>",
                ]
                for ch in result.charities
            ],
        )
        add_html_table(
            "FCA Firms",
            ["FRN", "Name", "Status", "Type", "Company"],
            [
                [
                    f"<td>{_esc(f.firm_reference_number)}</td>",
                    f"<td>{_esc(f.firm_name)}</td>",
                    f"<td>{_esc(f.status or '-')}</td>",
                    f"<td>{_esc(f.firm_type or '-')}</td>",
                    f"<td>{_esc(f.company_number or '-')}</td>",
                ]
                for f in result.fca_firms
            ],
        )
        add_html_table(
            "FCA Individuals",
            ["IRN", "Name", "Status", "Firm"],
            [
                [
                    f"<td>{_esc(ind.individual_reference_number)}</td>",
                    f"<td>{_esc(ind.name)}</td>",
                    f"<td>{_esc(ind.status or '-')}</td>",
                    f"<td>{_esc(ind.firm_name or '-')}</td>",
                ]
                for ind in result.fca_individuals
            ],
        )
        add_html_table(
            "Political Donations",
            ["Donor", "Recipient", "Amount", "Type", "Date"],
            [
                [
                    f"<td>{_esc(d.donor_name)}</td>",
                    f"<td>{_esc(d.recipient_name)}</td>",
                    f"<td>{_esc(f'£{d.amount:,.0f}')}</td>",
                    f"<td>{_esc(d.donation_type or '-')}</td>",
                    f"<td>{_esc(d.accepted_date or d.received_date or '-')}</td>",
                ]
                for d in result.donations
            ],
        )
        add_html_table(
            "Crimes",
            ["Category", "Street", "Month", "Outcome"],
            [
                [
                    f"<td>{_esc(cr.category)}</td>",
                    f"<td>{_esc(cr.street_name or '-')}</td>",
                    f"<td>{_esc(cr.month)}</td>",
                    f"<td>{_esc(cr.outcome_status or '-')}</td>",
                ]
                for cr in result.crimes
            ],
        )
        add_html_table(
            "Sanctioned Entities",
            ["Name", "Type", "Regime", "Nationality"],
            [
                [
                    f"<td>{_esc(s.name)}</td>",
                    f"<td>{_esc(s.entity_type)}</td>",
                    f"<td>{_esc(s.regime or '-')}</td>",
                    f"<td>{_esc(s.nationality or '-')}</td>",
                ]
                for s in result.sanctioned_entities
            ],
        )
        add_html_table(
            "Insolvency Records",
            ["Name", "Type", "Status", "Date"],
            [
                [
                    f"<td>{_esc(((r.forenames or '') + ' ' + r.surname).strip())}</td>",
                    f"<td>{_esc(r.case_type)}</td>",
                    f"<td>{_esc(r.status or '-')}</td>",
                    f"<td>{_esc(r.start_date or '-')}</td>",
                ]
                for r in result.insolvency_records
            ],
        )
        add_html_table(
            "Disqualified Directors",
            ["Name", "From", "Until", "Reason", "Companies"],
            [
                [
                    f"<td>{_esc(d.name)}</td>",
                    f"<td>{_esc(d.disqualified_from or '-')}</td>",
                    f"<td>{_esc(d.disqualified_until or '-')}</td>",
                    f"<td>{_esc(d.reason or '-')}</td>",
                    f"<td>{_esc(', '.join(d.company_names) or '-')}</td>",
                ]
                for d in result.disqualified_directors
            ],
        )
        add_html_table(
            "Persons with Significant Control (PSC)",
            ["Company", "Name", "Kind", "Notified", "Nature of Control"],
            [
                [
                    f"<td>{_esc(p.company_number)}</td>",
                    f"<td>{_esc(p.name)}</td>",
                    f"<td>{_esc(p.kind)}</td>",
                    f"<td>{_esc(p.notified_on or '-')}</td>",
                    f"<td>{_esc(', '.join(p.natures_of_control) or '-')}</td>",
                ]
                for p in result.psc_records
            ],
        )
        add_html_table(
            "Property Transactions",
            ["Address", "Price", "Type", "Tenure", "Date"],
            [
                [
                    f"<td>{_esc(tx.full_address or '-')}</td>",
                    f"<td>{_esc(f'£{tx.price:,}')}</td>",
                    f"<td>{_esc(tx.property_type_name or '-')}</td>",
                    f"<td>{_esc(tx.tenure_name or '-')}</td>",
                    f"<td>{_esc(tx.transaction_date or '-')}</td>",
                ]
                for tx in result.property_transactions
            ],
        )
        add_html_table(
            "Food Establishments",
            ["Name", "Rating", "Postcode", "Inspected"],
            [
                [
                    f"<td>{_esc(e.business_name)}</td>",
                    f"<td>{_esc(e.rating_value or '-')}</td>",
                    f"<td>{_esc(e.postcode or '-')}</td>",
                    f"<td>{_esc(e.rating_date or '-')}</td>",
                ]
                for e in result.food_establishments
            ],
        )
        add_html_table(
            "Gazette Notices",
            ["Title", "Type", "Published"],
            [
                [
                    f"<td>{_esc(g.title)}</td>",
                    f"<td>{_esc(g.notice_type or '-')}</td>",
                    f"<td>{_esc(g.publication_date or '-')}</td>",
                ]
                for g in result.gazette_notices
            ],
        )
        add_html_table(
            "CQC Locations",
            ["Name", "Provider", "Rating", "Postcode", "Report Date"],
            [
                [
                    f"<td>{_esc(loc.name)}</td>",
                    f"<td>{_esc(loc.provider_name or '-')}</td>",
                    f"<td>{_esc(loc.overall_rating or '-')}</td>",
                    f"<td>{_esc(loc.postcode or '-')}</td>",
                    f"<td>{_esc(loc.report_date or '-')}</td>",
                ]
                for loc in result.cqc_locations
            ],
        )

        if result.errors:
            parts.append("        <h2>Errors</h2>\n")
            for source, error in result.errors.items():
                parts.append(
                    f'        <div class="error"><strong>{_esc(source)}:</strong> '
                    f"{_esc(error)}</div>\n"
                )

        parts.append("\n    </div>\n</body>\n</html>\n")
        return "".join(parts)

    def _profile_to_json(self, profile: EntityProfile) -> str:
        """Convert entity profile to JSON."""
        data = {
            "primary_name": profile.primary_name,
            "entity_type": profile.entity_type.value,
            "sources": profile.sources,
            "total_records": profile.total_records,
            "created_at": profile.created_at.isoformat(),
            "companies": _dump_models(profile.companies),
            "officers": _dump_models(profile.officers),
            "legal_cases": _dump_models(profile.legal_cases),
            "contracts": _dump_models(profile.contracts),
            "vehicles": _dump_models(profile.vehicles),
            "addresses": _dump_models(profile.addresses),
            "links": [
                {
                    "source_type": link.source_entity.entity_type.value,
                    "target_type": link.target_entity.entity_type.value,
                    "link_type": link.link_type,
                    "confidence": link.confidence,
                    "evidence": link.evidence,
                }
                for link in profile.links
            ],
        }
        return json.dumps(data, indent=2, default=str)

    def _profile_to_markdown(self, profile: EntityProfile) -> str:
        """Convert entity profile to Markdown."""
        lines = [
            f"# Entity Profile: {profile.primary_name}",
            "",
            f"**Type:** {profile.entity_type.value}",
            f"**Sources:** {', '.join(profile.sources)}",
            f"**Total Records:** {profile.total_records}",
            f"**Generated:** {profile.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}",
            "",
        ]
        if profile.addresses:
            lines.extend(["## Known Addresses", ""])
            for addr in profile.addresses:
                lines.append(f"- {addr}")
            lines.append("")
        if profile.links:
            lines.extend(["## Cross-Source Correlations", ""])
            for link in profile.links:
                confidence_pct = int(link.confidence * 100)
                lines.append(
                    f"- **{confidence_pct}%** {link.source_entity.entity_type.value} → "
                    f"{link.target_entity.entity_type.value} ({link.link_type})"
                )
                for ev in link.evidence:
                    lines.append(f"  - {ev}")
            lines.append("")
        return "\n".join(lines)

    def _profile_to_html(self, profile: EntityProfile) -> str:
        """Convert entity profile to XSS-safe HTML."""
        link_blocks: list[str] = []
        for link in profile.links:
            if link.confidence >= 0.8:
                level = "high"
            elif link.confidence >= 0.6:
                level = "medium"
            else:
                level = "low"
            src_type = _esc(link.source_entity.entity_type.value)
            tgt_type = _esc(link.target_entity.entity_type.value)
            ltype = _esc(link.link_type)
            link_blocks.append(
                f'        <div class="link">\n'
                f'            <span class="confidence {level}">'
                f"{int(link.confidence * 100)}%</span>\n"
                f"            {src_type} → {tgt_type} ({ltype})\n"
                f"        </div>"
            )
        links_html = "\n".join(link_blocks)
        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>Entity Profile: {_esc(profile.primary_name)}</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 40px; background: #f5f5f5; }}
        .container {{
            max-width: 1200px; margin: 0 auto; background: white;
            padding: 30px; border-radius: 8px;
        }}
        h1 {{ color: #1a365d; }}
        .meta {{ color: #718096; }}
        .link {{ background: #f7fafc; padding: 10px; margin: 5px 0; border-radius: 5px; }}
        .confidence {{ display: inline-block; padding: 2px 8px; border-radius: 3px; color: white; }}
        .high {{ background: #38a169; }}
        .medium {{ background: #d69e2e; }}
        .low {{ background: #e53e3e; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>Entity Profile: {_esc(profile.primary_name)}</h1>
        <p class="meta">
            <strong>Type:</strong> {_esc(profile.entity_type.value)} |
            <strong>Sources:</strong> {_esc(', '.join(profile.sources))} |
            <strong>Records:</strong> {profile.total_records}
        </p>
        <h2>Correlations</h2>
        {links_html}
    </div>
</body>
</html>
"""
