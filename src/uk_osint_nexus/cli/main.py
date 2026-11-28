"""Main CLI interface for UK OSINT Nexus."""

import asyncio
from pathlib import Path
from typing import Coroutine, Optional, TypeVar

import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.tree import Tree

from ..core.correlator import EntityCorrelator
from ..core.search import DataSources, SearchOptions, UnifiedSearch
from ..export.exporter import Exporter, ExportFormat
from ..models.entities import Vehicle
from ..primitives.parsing import is_uk_company_number
from ..primitives.sources import SOURCE_REGISTRY, AuthRequirement

app = typer.Typer(
    name="osint",
    help="UK OSINT Nexus - Unified UK Open Source Intelligence Tool",
    no_args_is_help=True,
)
console = Console()
T = TypeVar("T")


def run_async(coro: Coroutine[object, object, T]) -> T:
    """Run an async coroutine cleanly using ``asyncio.run``."""
    return asyncio.run(coro)


@app.command()
def search(
    query: str = typer.Argument(..., help="Search query (name, company, registration, etc.)"),
    companies: bool = typer.Option(
        True, "--companies/--no-companies", help="Search Companies House"
    ),
    vehicles: bool = typer.Option(True, "--vehicles/--no-vehicles", help="Search MOT History"),
    legal: bool = typer.Option(True, "--legal/--no-legal", help="Search BAILII legal records"),
    contracts: bool = typer.Option(
        True, "--contracts/--no-contracts", help="Search Contracts Finder"
    ),
    max_results: int = typer.Option(10, "--max", "-m", help="Max results per source"),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Export results to JSON file"
    ),
    correlate: bool = typer.Option(
        True, "--correlate/--no-correlate", help="Find cross-source links"
    ),
) -> None:
    """Search across UK OSINT data sources."""
    sources = DataSources.NONE
    if companies:
        sources |= DataSources.COMPANIES_HOUSE
    if vehicles:
        sources |= DataSources.MOT_HISTORY
    if legal:
        sources |= DataSources.BAILII
    if contracts:
        sources |= DataSources.CONTRACTS_FINDER

    if sources == DataSources.NONE:
        console.print("[red]Error: At least one data source must be enabled[/red]")
        raise typer.Exit(1)

    options = SearchOptions(sources=sources, max_results_per_source=max_results)

    async def do_search():
        async with UnifiedSearch() as searcher:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(f"Searching for '{query}'...", total=None)
                res = await searcher.search(query, options)
                progress.remove_task(task)
            return res

    result = run_async(do_search())

    console.print()
    console.print(Panel(f"[bold]Search Results for: {query}[/bold]", style="blue"))
    console.print()

    if result.companies:
        table = Table(title=f"Companies ({len(result.companies)})", show_header=True)
        table.add_column("Number", style="cyan")
        table.add_column("Name", style="green")
        table.add_column("Status")
        table.add_column("Type")
        table.add_column("Created")
        for comp in result.companies[:max_results]:
            status_style = "green" if comp.is_active else "red"
            table.add_row(
                comp.company_number,
                comp.company_name,
                f"[{status_style}]{comp.company_status or 'Unknown'}[/{status_style}]",
                comp.company_type or "-",
                str(comp.date_of_creation) if comp.date_of_creation else "-",
            )
        console.print(table)
        console.print()

    if result.officers:
        table = Table(title=f"Officers/Directors ({len(result.officers)})", show_header=True)
        table.add_column("Name", style="green")
        table.add_column("Role")
        table.add_column("Company")
        table.add_column("Appointed")
        table.add_column("Status")
        for off in result.officers[:max_results]:
            status = "[green]Active[/green]" if off.is_active else "[red]Resigned[/red]"
            table.add_row(
                off.name,
                off.role,
                off.company_name or "-",
                str(off.appointed_on) if off.appointed_on else "-",
                status,
            )
        console.print(table)
        console.print()

    if result.vehicles:
        table = Table(title=f"Vehicles ({len(result.vehicles)})", show_header=True)
        table.add_column("Registration", style="cyan")
        table.add_column("Make", style="green")
        table.add_column("Model")
        table.add_column("Colour")
        table.add_column("MOT Status")
        table.add_column("MOT Expiry")
        for veh in result.vehicles:
            mot_style = "green" if veh.mot_status in ("PASSED", "Valid") else "red"
            table.add_row(
                veh.registration_number,
                veh.make or "-",
                getattr(veh, "model", None) or "-",
                veh.colour or "-",
                f"[{mot_style}]{veh.mot_status or 'Unknown'}[/{mot_style}]",
                str(veh.mot_expiry_date) if veh.mot_expiry_date else "-",
            )
        console.print(table)
        console.print()

    if result.legal_cases:
        table = Table(title=f"Legal Cases ({len(result.legal_cases)})", show_header=True)
        table.add_column("Citation", style="cyan")
        table.add_column("Case Name", style="green", max_width=40)
        table.add_column("Court")
        table.add_column("Date")
        for case in result.legal_cases[:max_results]:
            table.add_row(
                case.neutral_citation or "-",
                case.case_name[:40] + "..." if len(case.case_name) > 40 else case.case_name,
                case.court or "-",
                str(case.date_judgment) if case.date_judgment else "-",
            )
        console.print(table)
        console.print()

    if result.contracts:
        table = Table(title=f"Government Contracts ({len(result.contracts)})", show_header=True)
        table.add_column("ID", style="cyan", max_width=15)
        table.add_column("Title", style="green", max_width=35)
        table.add_column("Buyer")
        table.add_column("Value")
        table.add_column("Status")
        for contract in result.contracts[:max_results]:
            value = "-"
            if contract.awarded_value:
                value = f"£{contract.awarded_value:,.0f}"
            elif contract.value_high:
                value = f"£{contract.value_high:,.0f}"
            buyer_disp = (
                contract.buyer_name[:20] + "..."
                if contract.buyer_name and len(contract.buyer_name) > 20
                else (contract.buyer_name or "-")
            )
            table.add_row(
                contract.notice_id[:15] if contract.notice_id else "-",
                contract.title[:35] + "..." if len(contract.title) > 35 else contract.title,
                buyer_disp,
                value,
                contract.status or "-",
            )
        console.print(table)
        console.print()

    if result.errors:
        console.print("[yellow]Errors during search:[/yellow]")
        for source, error in result.errors.items():
            console.print(f"  [red]{source}[/red]: {error}")
        console.print()

    if correlate and result.has_results:
        correlator = EntityCorrelator()
        mot_vehicles = [v for v in result.vehicles if isinstance(v, Vehicle)]
        profile = correlator.build_profile(
            name=query,
            companies=result.companies,
            officers=result.officers,
            legal_cases=result.legal_cases,
            contracts=result.contracts,
            vehicles=mot_vehicles,
        )
        if profile.links:
            console.print(Panel("[bold]Cross-Source Correlations[/bold]", style="magenta"))
            for link in profile.links[:10]:
                confidence_pct = int(link.confidence * 100)
                style = (
                    "green" if confidence_pct >= 80 else "yellow" if confidence_pct >= 60 else "red"
                )
                console.print(
                    f"  [{style}]{confidence_pct}%[/{style}] "
                    f"{link.source_entity.entity_type.value} → "
                    f"{link.target_entity.entity_type.value} "
                    f"([dim]{link.link_type}[/dim])"
                )
                for ev in link.evidence[:2]:
                    console.print(f"       [dim]{ev}[/dim]")
            console.print()

    console.print(f"[bold]Total Results: {result.total_results}[/bold]")

    if output:
        Exporter().export_search_result(result, ExportFormat.JSON, output)
        console.print(f"[green]Results exported to: {output}[/green]")


@app.command()
def company(
    query: str = typer.Argument(..., help="Company name or number"),
    officers: bool = typer.Option(True, "--officers/--no-officers", help="Include officers"),
    filings: bool = typer.Option(False, "--filings", "-f", help="Include recent filings"),
    contracts_flag: bool = typer.Option(
        True, "--contracts/--no-contracts", help="Search for contracts"
    ),
) -> None:
    """Search for a specific company."""

    async def do_search():
        async with UnifiedSearch() as searcher:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(f"Looking up company '{query}'...", total=None)
                ch_client = searcher._get_companies_house()

                if is_uk_company_number(query):
                    try:
                        found = await ch_client.get_company(query)
                        companies = [found]
                    except Exception:
                        companies = await ch_client.search_companies(query, items_per_page=5)
                else:
                    companies = await ch_client.search_companies(query, items_per_page=5)

                company_officers = []
                filing_history = []
                if companies and officers:
                    company_officers = await ch_client.get_company_officers(
                        companies[0].company_number
                    )
                if companies and filings:
                    filing_history = await ch_client.get_company_filing_history(
                        companies[0].company_number, items_per_page=10
                    )

                contract_results = []
                if contracts_flag and companies:
                    cf_client = searcher._get_contracts_finder()
                    contract_results = await cf_client.search_contracts(
                        supplier_name=companies[0].company_name,
                        page_size=10,
                    )

                progress.remove_task(task)
                return companies, company_officers, filing_history, contract_results

    companies, company_officers, filing_history, contract_results = run_async(do_search())
    if not companies:
        console.print(f"[red]No company found for: {query}[/red]")
        raise typer.Exit(1)

    comp = companies[0]
    tree = Tree(f"[bold blue]{comp.company_name}[/bold blue]")
    info = tree.add("[bold]Company Information[/bold]")
    info.add(f"Number: [cyan]{comp.company_number}[/cyan]")
    status_style = "green" if comp.is_active else "red"
    info.add(f"Status: [{status_style}]{comp.company_status}[/{status_style}]")
    info.add(f"Type: {comp.company_type or 'Unknown'}")
    if comp.date_of_creation:
        info.add(f"Incorporated: {comp.date_of_creation}")
    if comp.sic_codes:
        info.add(f"SIC Codes: {', '.join(comp.sic_codes)}")
    if comp.registered_office_address:
        tree.add("[bold]Registered Address[/bold]").add(str(comp.registered_office_address))
    if company_officers:
        off_tree = tree.add(f"[bold]Officers ({len(company_officers)})[/bold]")
        for off in company_officers[:10]:
            status = "[green]Active[/green]" if off.is_active else "[red]Resigned[/red]"
            off_tree.add(f"{off.name} - {off.role} {status}")
    if filing_history:
        fil_tree = tree.add(f"[bold]Recent Filings ({len(filing_history)})[/bold]")
        for filing in filing_history[:5]:
            fil_tree.add(f"{filing.get('date', '?')} - {filing.get('description', 'Unknown')}")
    if contract_results:
        con_tree = tree.add(f"[bold]Government Contracts ({len(contract_results)})[/bold]")
        for con in contract_results[:5]:
            value = f"£{con.awarded_value:,.0f}" if con.awarded_value else "Unknown value"
            con_tree.add(f"{con.title[:50]}... - {value}")

    console.print()
    console.print(tree)
    console.print()


@app.command()
def vehicle(
    registration: str = typer.Argument(..., help="Vehicle registration number (e.g., AB12CDE)"),
) -> None:
    """Look up a vehicle by registration number."""

    async def do_search():
        async with UnifiedSearch() as searcher:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(f"Looking up vehicle '{registration}'...", total=None)
                mot_client = searcher._get_mot_history()
                vehicles = await mot_client.get_vehicle_mot_history(registration)
                progress.remove_task(task)
                return vehicles

    vehicles = run_async(do_search())
    if not vehicles:
        console.print(f"[red]No vehicle found for registration: {registration}[/red]")
        console.print(
            "[dim]Note: MOT history is only available for vehicles that have had an MOT test[/dim]"
        )
        raise typer.Exit(1)

    veh = vehicles[0]
    tree = Tree(f"[bold blue]{veh.registration_number}[/bold blue]")
    info = tree.add("[bold]Vehicle Information[/bold]")
    info.add(f"Make: [green]{veh.make or 'Unknown'}[/green]")
    info.add(f"Model: {veh.model or 'Unknown'}")
    info.add(f"Colour: {veh.colour or 'Unknown'}")
    info.add(f"Fuel Type: {veh.fuel_type or 'Unknown'}")
    if veh.year_of_manufacture:
        info.add(f"Year: {veh.year_of_manufacture}")
    if veh.date_of_first_registration:
        info.add(f"First Registered: {veh.date_of_first_registration}")

    mot_style = "green" if veh.mot_status == "PASSED" else "red"
    mot_tree = tree.add("[bold]MOT Status[/bold]")
    mot_tree.add(f"Status: [{mot_style}]{veh.mot_status or 'Unknown'}[/{mot_style}]")
    if veh.mot_expiry_date:
        mot_tree.add(f"Expires: {veh.mot_expiry_date}")

    if veh.mot_history:
        hist_tree = tree.add(f"[bold]MOT History ({len(veh.mot_history)} tests)[/bold]")
        for test in veh.mot_history[:5]:
            res = test.get("test_result", "Unknown")
            res_style = "green" if res == "PASSED" else "red"
            test_node = hist_tree.add(
                f"[{res_style}]{res}[/{res_style}] - {test.get('test_date', 'Unknown date')} "
                f"({test.get('odometer_value', '?')} {test.get('odometer_unit', 'mi')})"
            )
            for defect in test.get("defects", [])[:3]:
                dtype = defect.get("type", "")
                dtext = defect.get("text", "")
                if dtype == "DANGEROUS":
                    test_node.add(f"[red]DANGEROUS: {dtext}[/red]")
                elif dtype == "MAJOR":
                    test_node.add(f"[yellow]MAJOR: {dtext}[/yellow]")
                else:
                    test_node.add(f"[dim]{dtype}: {dtext}[/dim]")

    console.print()
    console.print(tree)
    console.print()


@app.command()
def legal(
    query: str = typer.Argument(..., help="Search term (case name, party name, keywords)"),
    court: Optional[str] = typer.Option(
        None, "--court", "-c", help="Filter by court (uksc, ewca, ewhc, etc.)"
    ),
    max_results: int = typer.Option(10, "--max", "-m", help="Maximum results"),
) -> None:
    """Search BAILII for legal cases."""

    async def do_search():
        async with UnifiedSearch() as searcher:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(f"Searching BAILII for '{query}'...", total=None)
                cases = await searcher._get_bailii().search(
                    query, court=court, max_results=max_results
                )
                progress.remove_task(task)
                return cases

    cases = run_async(do_search())
    if not cases:
        console.print(f"[yellow]No cases found for: {query}[/yellow]")
        raise typer.Exit(0)

    table = Table(title=f"Legal Cases for '{query}'", show_header=True)
    table.add_column("Citation", style="cyan")
    table.add_column("Case Name", style="green", max_width=50)
    table.add_column("Court")
    table.add_column("Date")
    table.add_column("URL", max_width=30)
    for case in cases:
        url_disp = (
            case.full_text_url[:30] + "..."
            if case.full_text_url and len(case.full_text_url) > 30
            else (case.full_text_url or "-")
        )
        table.add_row(
            case.neutral_citation or "-",
            case.case_name[:50] + "..." if len(case.case_name) > 50 else case.case_name,
            case.court or "-",
            str(case.date_judgment) if case.date_judgment else "-",
            url_disp,
        )

    console.print()
    console.print(table)
    console.print()
    console.print(f"[dim]Found {len(cases)} cases[/dim]")


@app.command()
def contracts(
    query: Optional[str] = typer.Argument(None, help="Search keyword"),
    buyer: Optional[str] = typer.Option(None, "--buyer", "-b", help="Filter by buyer name"),
    supplier: Optional[str] = typer.Option(
        None, "--supplier", "-s", help="Filter by supplier name"
    ),
    status: Optional[str] = typer.Option(
        None, "--status", help="Filter by status (Open, Closed, Awarded)"
    ),
    max_results: int = typer.Option(10, "--max", "-m", help="Maximum results"),
) -> None:
    """Search Contracts Finder for government contracts."""

    async def do_search():
        async with UnifiedSearch() as searcher:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task("Searching Contracts Finder...", total=None)
                res = await searcher._get_contracts_finder().search_contracts(
                    query=query,
                    buyer_name=buyer,
                    supplier_name=supplier,
                    status=status,
                    page_size=max_results,
                )
                progress.remove_task(task)
                return res

    results = run_async(do_search())
    if not results:
        console.print("[yellow]No contracts found[/yellow]")
        raise typer.Exit(0)

    table = Table(title="Government Contracts", show_header=True)
    table.add_column("Title", style="green", max_width=40)
    table.add_column("Buyer", max_width=25)
    table.add_column("Supplier", max_width=25)
    table.add_column("Value")
    table.add_column("Status")
    table.add_column("Published")
    for contract in results:
        value = "-"
        if contract.awarded_value:
            value = f"£{contract.awarded_value:,.0f}"
        elif contract.value_high:
            value = f"≤£{contract.value_high:,.0f}"
        buyer_disp = (
            contract.buyer_name[:25] + "..."
            if contract.buyer_name and len(contract.buyer_name) > 25
            else (contract.buyer_name or "-")
        )
        supplier_disp = (
            contract.supplier_name[:25] + "..."
            if contract.supplier_name and len(contract.supplier_name) > 25
            else (contract.supplier_name or "-")
        )
        table.add_row(
            contract.title[:40] + "..." if len(contract.title) > 40 else contract.title,
            buyer_disp,
            supplier_disp,
            value,
            contract.status or "-",
            str(contract.published_date.date()) if contract.published_date else "-",
        )

    console.print()
    console.print(table)
    console.print()
    console.print(f"[dim]Found {len(results)} contracts[/dim]")


@app.command()
def web(
    host: str = typer.Option("0.0.0.0", "--host", "-h", help="Host to bind to"),
    port: int = typer.Option(8000, "--port", "-p", help="Port to bind to"),
    reload: bool = typer.Option(
        False, "--reload", "-r", help="Enable auto-reload for development"
    ),
) -> None:
    """Start the web interface server."""
    console.print()
    console.print(Panel("[bold]UK OSINT Nexus Web Interface[/bold]", style="blue"))
    console.print()
    console.print(f"Starting server at [cyan]http://{host}:{port}[/cyan]")
    console.print("[dim]Press Ctrl+C to stop[/dim]")
    console.print()

    from ..web.server import run_server

    run_server(host=host, port=port, reload=reload)


@app.command()
def config() -> None:
    """Show current configuration and API key status across all 17 sources."""
    from ..utils.config import get_config

    cfg = get_config()
    console.print()
    console.print(Panel("[bold]UK OSINT Nexus Configuration[/bold]", style="blue"))
    console.print()

    console.print("[bold]API Keys:[/bold]")
    key_checks = [
        ("Companies House", cfg.has_companies_house_key()),
        ("MOT History", cfg.has_mot_history_key()),
        ("Charity Commission", cfg.has_charity_commission_key()),
        ("FCA Register", cfg.has_fca_credentials()),
        ("DVLA Vehicle", cfg.has_dvla_key()),
    ]
    for label, configured in key_checks:
        badge = "[green]Configured[/green]" if configured else "[yellow]Not set[/yellow]"
        console.print(f"  {label}: {badge}")
    console.print()

    console.print("[bold]Open Sources (no API key required):[/bold]")
    for spec in SOURCE_REGISTRY:
        if spec.auth_requirement == AuthRequirement.NONE:
            console.print(f"  [green]✓[/green] {spec.display_name}")
    console.print()

    console.print("[bold]Paths:[/bold]")
    console.print(f"  Cache: {cfg.cache_dir}")
    console.print(f"  Database: {cfg.database_path}")


if __name__ == "__main__":
    app()
