"""Async concurrency, chaos, single-flight cache, and adapter resilience tests."""

import asyncio

import httpx
import pytest

from uk_osint_nexus.api.base import APIError, BaseAPIClient
from uk_osint_nexus.api.charity_commission import CharityCommissionClient
from uk_osint_nexus.api.companies_house import CompaniesHouseClient
from uk_osint_nexus.api.companies_house_extended import CompaniesHouseExtendedClient
from uk_osint_nexus.api.contracts_finder import ContractsFinderClient
from uk_osint_nexus.api.cqc import CQCClient
from uk_osint_nexus.api.fca_register import FCARegisterClient
from uk_osint_nexus.api.food_standards import FoodStandardsClient
from uk_osint_nexus.api.gazette import GazetteClient
from uk_osint_nexus.api.insolvency_service import InsolvencyServiceClient
from uk_osint_nexus.api.land_registry import LandRegistryClient
from uk_osint_nexus.api.police_data import PoliceDataClient
from uk_osint_nexus.api.uk_sanctions import UKSanctionsClient
from uk_osint_nexus.core.search import DataSources, SearchOptions, UnifiedSearch
from uk_osint_nexus.primitives.cache import SingleFlightCache
from uk_osint_nexus.primitives.resilience import CircuitBreakerConfig, CircuitState, ErrorCode
from uk_osint_nexus.primitives.sources import SearchStatus, SourceId, SourceStatus
from uk_osint_nexus.scrapers.bailii import BAILIIScraper


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def noop_sleep(_seconds: float) -> None:
    await asyncio.sleep(0)


class _DummyClient(BaseAPIClient):
    @property
    def source_name(self) -> str:
        return "dummy"

    async def search(self, query: str, **kwargs):
        return [await self.get("/items", params={"q": query})]


async def test_single_flight_cache_coalesces_stampede_and_handles_ttl():
    clock = FakeClock(10.0)
    cache: SingleFlightCache[str, str] = SingleFlightCache(
        ttl_seconds=60.0,
        max_entries=3,
        clock=clock,
    )
    load_count = 0
    gate = asyncio.Event()

    async def loader() -> str:
        nonlocal load_count
        load_count += 1
        await gate.wait()
        return f"val-{load_count}"

    tasks = [asyncio.create_task(cache.get_or_load("k", loader)) for _ in range(50)]
    await asyncio.sleep(0)
    assert cache.in_flight_count == 1
    gate.set()
    results = await asyncio.gather(*tasks)
    assert results == ["val-1"] * 50
    assert load_count == 1
    assert cache.in_flight_count == 0

    # Still fresh -> 0 loads
    assert await cache.get_or_load("k", loader) == "val-1"
    assert load_count == 1

    # Advance past TTL -> coalesced reload
    clock.advance(61.0)
    gate = asyncio.Event()
    tasks2 = [asyncio.create_task(cache.get_or_load("k", loader)) for _ in range(10)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*tasks2) == ["val-2"] * 10
    assert load_count == 2


async def test_single_flight_cache_error_and_cancellation_never_poison_slot():
    clock = FakeClock(0.0)
    cache: SingleFlightCache[str, str] = SingleFlightCache(
        ttl_seconds=10.0,
        stale_on_error=True,
        clock=clock,
    )

    # 1. Error clears in-flight slot cleanly
    async def failing_loader() -> str:
        await asyncio.sleep(0)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await asyncio.gather(*(cache.get_or_load("k", failing_loader) for _ in range(5)))
    assert cache.in_flight_count == 0

    # 2. Subsequent load succeeds
    async def ok_loader() -> str:
        return "fresh-value"

    assert await cache.get_or_load("k", ok_loader) == "fresh-value"

    # 3. After TTL expiry, stale_on_error serves stale value when refresh fails
    clock.advance(11.0)
    assert await cache.get_or_load("k", failing_loader) == "fresh-value"
    assert cache.in_flight_count == 0

    # 4. Cancelling 1 waiter does not abort shared fetch for remaining waiters
    gate = asyncio.Event()

    async def slow_loader() -> str:
        await gate.wait()
        return "loaded"

    w1 = asyncio.create_task(cache.get_or_load("k2", slow_loader))
    w2 = asyncio.create_task(cache.get_or_load("k2", slow_loader))
    await asyncio.sleep(0)
    w1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await w1
    gate.set()
    assert await w2 == "loaded"
    assert cache.in_flight_count == 0

    # 5. Cancelling ALL waiters detaches slot cleanly
    gate2 = asyncio.Event()

    async def hung_loader() -> str:
        await gate2.wait()
        return "never"

    solo = asyncio.create_task(cache.get_or_load("k3", hung_loader))
    await asyncio.sleep(0)
    solo.cancel()
    with pytest.raises(asyncio.CancelledError):
        await solo
    assert cache.in_flight_count == 0


async def test_base_client_retries_html_error_body_and_circuit_breaker():
    clock = FakeClock(0.0)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if request.url.path == "/flaky":
            if attempts == 1:
                return httpx.Response(503, text="<html>Service Unavailable</html>")
            if attempts == 2:
                return httpx.Response(429, headers={"Retry-After": "1"}, text="Too Many Requests")
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/html200":
            return httpx.Response(200, text="<html><body>Maintenance Page</body></html>")
        if request.url.path == "/always500":
            return httpx.Response(500, text="Internal Server Error")
        if request.url.path == "/notfound":
            return httpx.Response(404, text="Not Found")
        return httpx.Response(200, json={})

    client = _DummyClient(
        base_url="https://example.gov.uk",
        max_retries=2,
        circuit_breaker_config=CircuitBreakerConfig(
            failure_threshold=2, recovery_timeout_seconds=10.0
        ),
        clock=clock,
        sleeper=noop_sleep,
        transport=httpx.MockTransport(handler),
    )
    async with client:
        # Recovers after 503 + 429 retries
        assert await client.get("/flaky") == {"ok": True}
        assert attempts == 3

        # HTML body on HTTP 200 -> structured PARSE_ERROR (not raw JSONDecodeError)
        with pytest.raises(APIError) as exc_info:
            await client.get("/html200")
        assert exc_info.value.error_code == ErrorCode.PARSE_ERROR
        assert client.circuit_breaker.state == CircuitState.CLOSED

        # 404 never retries and never trips breaker
        prev = attempts
        with pytest.raises(APIError) as exc_nf:
            await client.get("/notfound")
        assert exc_nf.value.error_code == ErrorCode.NOT_FOUND
        assert attempts == prev + 1
        assert client.circuit_breaker.state == CircuitState.CLOSED

        # Persistent 500s open the circuit breaker
        with pytest.raises(APIError):
            await client.get("/always500")
        with pytest.raises(APIError):
            await client.get("/always500")
        assert client.circuit_breaker.state == CircuitState.OPEN

        # While open, fails fast without touching transport
        prev = attempts
        with pytest.raises(APIError) as exc_open:
            await client.get("/always500")
        assert exc_open.value.error_code == ErrorCode.CIRCUIT_OPEN
        assert attempts == prev


async def test_adapter_bug_fix_regressions_with_mock_transport():
    # 1. InsolvencyService: HTML GET session + POST form (no longer JSON-parses HTML!)
    insolvency_requests: list[tuple[str, str]] = []

    def insolvency_handler(req: httpx.Request) -> httpx.Response:
        insolvency_requests.append((req.method, req.url.path))
        if req.method == "GET":
            return httpx.Response(
                200,
                text="<html><form></form></html>",
                headers={"Set-Cookie": "ASPSESSIONID=abc123; Path=/"},
            )
        return httpx.Response(
            200,
            text=(
                '<table class="results">'
                "<tr><th>Surname</th><th>Forenames</th><th>Type</th><th>Status</th><th>Date</th></tr>"
                "<tr><td>DOE</td><td>John</td><td>Bankruptcy</td><td>Current</td><td>12/01/2024</td></tr>"
                "</table>"
            ),
        )

    async with InsolvencyServiceClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(insolvency_handler)
    ) as ins_client:
        recs = await ins_client.search_by_name("Doe", "John")
        assert len(recs) == 1
        assert recs[0].surname == "DOE"
        assert insolvency_requests == [
            ("GET", "/IESdatabase/viewdirectory.asp"),
            ("POST", "/IESdatabase/viewdebtor-results-t.asp"),
        ]

    # 2. CharityCommission & FCARegister accept limit= and safely encode queries with spaces/&
    seen_urls: list[str] = []

    def charity_fca_handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if "charitycommission" in str(req.url):
            return httpx.Response(
                200,
                json=[{"reg_charity_number": 1001, "charity_name": "Arts & Crafts Trust"}],
            )
        return httpx.Response(
            200,
            json={"Data": [{"FRN": "555", "Organisation Name": "A & B Finance"}]},
        )

    async with CharityCommissionClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(charity_fca_handler)
    ) as cc:
        charities = await cc.search_charities("Arts & Crafts", limit=5)
        assert len(charities) == 1
        assert "Arts%20%26%20Crafts" in seen_urls[-1]

    async with FCARegisterClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(charity_fca_handler)
    ) as fca:
        firms = await fca.search_firms("A & B", limit=5)
        assert len(firms) == 1
        assert "q=A+%26+B" in seen_urls[-1] or "q=A%20%26%20B" in seen_urls[-1]

    # 3. UKSanctions: concurrent requests coalesce into 1 XML download + URL fallback
    sanction_hits = 0

    def sanctions_handler(req: httpx.Request) -> httpx.Response:
        nonlocal sanction_hits
        sanction_hits += 1
        if "ofsistorage" in str(req.url):
            return httpx.Response(503, text="down")
        return httpx.Response(
            200,
            text=(
                "<ConList><Target GroupId='1'><Regime>Test</Regime>"
                "<Individual><Name><NamePart>Alexei Volkov</NamePart></Name></Individual>"
                "</Target></ConList>"
            ),
        )

    async with UKSanctionsClient(
        max_retries=0,
        sleeper=noop_sleep,
        transport=httpx.MockTransport(sanctions_handler),
    ) as sanc:
        batches = await asyncio.gather(*(sanc.search_by_name("Volkov") for _ in range(15)))
        assert all(len(b) == 1 for b in batches)
        # 1 failed backup + 1 succeeded primary = 2 total HTTP hits for 15 concurrent callers!
        assert sanction_hits == 2

    # 4. CQC: bounded concurrency, null ratings safe, "Not rated" does not crash search_care_homes
    def cqc_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/public/v1/locations":
            return httpx.Response(
                200,
                json={"locations": [{"locationId": "1-1"}, {"locationId": "1-2"}]},
            )
        if req.url.path.endswith("/1-1"):
            return httpx.Response(
                200,
                json={
                    "locationId": "1-1",
                    "name": "Good Home",
                    "currentRatings": {"overall": {"rating": "Good"}},
                },
            )
        return httpx.Response(
            200,
            json={
                "locationId": "1-2",
                "name": "Unrated Home",
                "currentRatings": None,
            },
        )

    async with CQCClient(sleeper=noop_sleep, transport=httpx.MockTransport(cqc_handler)) as cqc:
        homes = await cqc.search_care_homes(postcode="SW1A 1AA", min_rating="Good")
        assert [h.name for h in homes] == ["Good Home"]

    # 5. PoliceData: integer crime ID + null location + single-flight postcodes.io cache
    pc_hits = 0

    def police_handler(req: httpx.Request) -> httpx.Response:
        nonlocal pc_hits
        if "postcodes.io" in str(req.url):
            pc_hits += 1
            return httpx.Response(200, json={"result": {"latitude": 51.5, "longitude": -0.1}})
        return httpx.Response(
            200,
            json=[{"id": 12345678, "category": "theft", "month": "2024-01", "location": None}],
        )

    async with PoliceDataClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(police_handler)
    ) as police:
        res1, res2 = await asyncio.gather(
            police.get_crimes_by_postcode("SW1A 1AA"),
            police.get_crimes_by_postcode("SW1A 1AA"),
        )
        assert pc_hits == 1
        assert res1[0].crime_id == "12345678"
        assert len(res2) == 1

    # 6. FoodStandards null scores/geocode + CompaniesHouse empty appointments + Gazette bad XML
    fsa = FoodStandardsClient()
    est = fsa._parse_establishment(
        {"FHRSID": 1, "BusinessName": "Null Cafe", "scores": None, "geocode": None}
    )
    assert est.hygiene_score is None and est.latitude is None

    ch = CompaniesHouseClient()
    off = ch._parse_officer({"name": "Alice", "links": {"officer": {"appointments": ""}}})
    assert off.officer_id is None

    gaz = GazetteClient()
    with pytest.raises(APIError) as gaz_err:
        gaz._parse_atom_feed("<not valid xml")
    assert gaz_err.value.error_code == ErrorCode.PARSE_ERROR

    # 7. LandRegistry empty dates in get_average_price + ContractsFinder None buyer/supplier filter
    def lr_handler(req: httpx.Request) -> httpx.Response:
        assert '\\"' in req.url.params["query"]
        return httpx.Response(
            200,
            json={"results": {"bindings": [{"pricePaid": {"value": "300000"}}]}},
        )

    async with LandRegistryClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(lr_handler)
    ) as lr:
        avg = await lr.get_average_price('SW1A"1AA')
        assert avg["average_price"] == 300000
        assert avg["most_recent"] is None

    def cf_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {"notice": {"id": "1", "title": "Contract A"}, "releases": [{"buyer": {}}]},
                    {
                        "notice": {"id": "2", "title": "Contract B"},
                        "releases": [{"buyer": {"name": "Cabinet Office"}}],
                    },
                ]
            },
        )

    async with ContractsFinderClient(
        sleeper=noop_sleep, transport=httpx.MockTransport(cf_handler)
    ) as cf:
        filtered = await cf.search_contracts(buyer_name="Cabinet")
        assert [c.notice_id for c in filtered] == ["2"]

    # 8. BAILII date_from/date_to filtering
    def bailii_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<html><body><ul>"
                '<li><a href="/uk/cases/UKSC/2020/1.html">[2020] UKSC 1 - Old Case</a></li>'
                '<li><a href="/uk/cases/UKSC/2024/2.html">[2024] UKSC 2 - New Case</a></li>'
                "</ul></body></html>"
            ),
        )

    async with BAILIIScraper(
        sleeper=noop_sleep, transport=httpx.MockTransport(bailii_handler)
    ) as bailii:
        from datetime import date as dt_date

        recent = await bailii.search("Case", date_from=dt_date(2023, 1, 1))
        assert [c.neutral_citation for c in recent] == ["[2024] UKSC 2"]


async def test_unified_search_preserves_partial_results_on_timeout_and_errors():
    """Verify 1 hanging source + 1 failing source NEVER discard completed sources' results."""
    hung_gate = asyncio.Event()

    async def fast_bailii_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='<a href="/uk/cases/UKSC/2024/9.html">[2024] UKSC 9 - Acme v Crown</a>',
        )

    async def failing_gazette_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="<html>Gateway Down</html>")

    async def hanging_sanctions_handler(_req: httpx.Request) -> httpx.Response:
        await hung_gate.wait()
        return httpx.Response(200, text="<ConList/>")

    async with UnifiedSearch() as searcher:
        searcher._clients[SourceId.BAILII] = BAILIIScraper(
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(fast_bailii_handler),
        )
        searcher._clients[SourceId.GAZETTE] = GazetteClient(
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(failing_gazette_handler),
        )
        searcher._clients[SourceId.UK_SANCTIONS] = UKSanctionsClient(
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(hanging_sanctions_handler),
        )

        result = await searcher.search(
            "Acme",
            SearchOptions(
                sources=DataSources.BAILII | DataSources.GAZETTE | DataSources.UK_SANCTIONS,
                per_source_timeout=0.05,
            ),
        )

        # Fast source's results preserved!
        assert len(result.legal_cases) == 1
        assert result.legal_cases[0].neutral_citation == "[2024] UKSC 9"

        # Both failure and timeout surfaced accurately (no silent swallowing!)
        assert "gazette" in result.errors
        assert "uk_sanctions" in result.errors
        assert result.search_status == SearchStatus.PARTIAL

        by_source = {o.source: o for o in result.source_outcomes}
        assert by_source[SourceId.BAILII].status == SourceStatus.OK
        assert by_source[SourceId.GAZETTE].status == SourceStatus.ERROR
        assert by_source[SourceId.UK_SANCTIONS].status == SourceStatus.TIMEOUT


async def test_circuit_breaker_half_open_unexpected_error_and_no_probe_hijack():
    """Verify HALF_OPEN probe never deadlocks on unexpected exceptions and cannot be hijacked."""
    clock = FakeClock(0.0)
    probe_gate = asyncio.Event()
    slow_gate = asyncio.Event()
    mode = "fail_500"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/slow":
            await slow_gate.wait()
            return httpx.Response(200, json={"slow": True})
        if mode == "fail_500":
            return httpx.Response(500, text="down")
        if mode == "unexpected":
            raise RuntimeError("unexpected transport crash")
        if mode == "probe_hang":
            await probe_gate.wait()
            return httpx.Response(200, json={"recovered": True})
        return httpx.Response(200, json={"ok": True})

    client = _DummyClient(
        base_url="https://example.gov.uk",
        max_retries=0,
        circuit_breaker_config=CircuitBreakerConfig(
            failure_threshold=1, recovery_timeout_seconds=10.0
        ),
        clock=clock,
        sleeper=noop_sleep,
        transport=httpx.MockTransport(handler),
    )

    async with client:
        # 1. Start a non-probe request while breaker is CLOSED
        non_probe_task = asyncio.create_task(client.get("/slow"))
        await asyncio.sleep(0)

        # Trip breaker to OPEN
        with pytest.raises(APIError):
            await client.get("/check")
        assert client.circuit_breaker.state == CircuitState.OPEN

        # Advance past recovery window -> HALF_OPEN
        clock.advance(10.0)
        assert client.circuit_breaker.state == CircuitState.HALF_OPEN

        # 2. Unexpected non-httpx exception during HALF_OPEN probe must release slot (no deadlock)
        mode = "unexpected"
        with pytest.raises(RuntimeError, match="unexpected transport crash"):
            await client.get("/check")
        assert client.circuit_breaker.state == CircuitState.HALF_OPEN

        # 3. Start a real HALF_OPEN probe; then cancel the old non-probe request.
        #    Cancelling the non-probe request MUST NOT hijack/release the live probe slot!
        mode = "probe_hang"
        probe_task = asyncio.create_task(client.get("/check"))
        await asyncio.sleep(0)

        non_probe_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await non_probe_task

        # A third request must still see CIRCUIT_OPEN while probe_task is in flight
        with pytest.raises(APIError) as exc_open:
            await client.get("/check")
        assert exc_open.value.error_code == ErrorCode.CIRCUIT_OPEN

        # Probe finishes -> breaker closes cleanly
        probe_gate.set()
        assert await probe_task == {"recovered": True}
        assert client.circuit_breaker.state == CircuitState.CLOSED


async def test_base_client_close_detaches_reference_before_aclose():
    """Verify BaseAPIClient.close() detaches self._client even if aclose() raises."""
    close_calls = 0

    class _FailingCloseClient:
        async def aclose(self) -> None:
            nonlocal close_calls
            close_calls += 1
            raise RuntimeError("aclose exploded")

    client = _DummyClient(base_url="https://example.gov.uk")
    client._client = _FailingCloseClient()  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="aclose exploded"):
        await client.close()
    assert client._client is None
    assert close_calls == 1

    # Second close() is a no-op and does not invoke aclose() again
    await client.close()
    assert close_calls == 1


async def test_single_flight_cache_serializes_across_async_cancel_unwind():
    """Verify peak_active <= 1 even when a new caller arrives during a cancelled loader's unwind."""
    clock = FakeClock(0.0)
    cache: SingleFlightCache[str, str] = SingleFlightCache(ttl_seconds=60.0, clock=clock)

    active = 0
    peak_active = 0
    loads = 0
    entered_loader = asyncio.Event()
    unwind_started = asyncio.Event()
    allow_unwind_finish = asyncio.Event()

    async def loader() -> str:
        nonlocal active, peak_active, loads
        loads += 1
        active += 1
        peak_active = max(peak_active, active)
        run_id = loads
        try:
            if run_id == 1:
                entered_loader.set()
                await asyncio.Future()  # wait until cancelled
            await asyncio.sleep(0)
            return f"result-{run_id}"
        except asyncio.CancelledError:
            unwind_started.set()
            await allow_unwind_finish.wait()
            raise
        finally:
            active -= 1

    t1 = asyncio.create_task(cache.get_or_load("key", loader))
    await entered_loader.wait()

    # Cancel sole caller -> loader #1 enters async cancel unwind
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    await unwind_started.wait()
    assert active == 1

    # Immediately launch two new callers while loader #1 is STILL unwinding
    t2 = asyncio.create_task(cache.get_or_load("key", loader))
    t3 = asyncio.create_task(cache.get_or_load("key", loader))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # Loader #2 must NOT have started yet!
    assert loads == 1
    assert active == 1
    assert peak_active == 1

    # Allow loader #1 to finish unwinding -> t2 & t3 coalesce into loader #2
    allow_unwind_finish.set()
    r2, r3 = await asyncio.gather(t2, t3)
    assert r2 == "result-2"
    assert r3 == "result-2"
    assert loads == 2
    assert active == 0
    assert peak_active == 1
    assert cache.in_flight_count == 0
    assert len(cache._cancelling) == 0


async def test_unified_search_timeouts_trip_breaker_and_surface_circuit_open():
    """Verify per-source timeouts trip the breaker and SKIPPED_CIRCUIT_OPEN surfaces in errors."""
    hung_gate = asyncio.Event()

    async def hanging_gazette(_req: httpx.Request) -> httpx.Response:
        await hung_gate.wait()
        return httpx.Response(200, text="<feed/>")

    async def ok_bailii(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='<a href="/uk/cases/UKSC/2024/1.html">[2024] UKSC 1 - Test Case</a>',
        )

    async with UnifiedSearch() as searcher:
        gaz = GazetteClient(
            max_retries=0,
            circuit_breaker_config=CircuitBreakerConfig(
                failure_threshold=2, recovery_timeout_seconds=60.0
            ),
            sleeper=noop_sleep,
            transport=httpx.MockTransport(hanging_gazette),
        )
        searcher._clients[SourceId.GAZETTE] = gaz
        searcher._clients[SourceId.BAILII] = BAILIIScraper(
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(ok_bailii),
        )

        # Two consecutive per-source timeouts trip Gazette's circuit breaker
        for _ in range(2):
            res = await searcher.search(
                "Acme",
                SearchOptions(sources=DataSources.GAZETTE, per_source_timeout=0.02),
            )
            assert res.search_status == SearchStatus.FAILED
            assert res.source_outcomes[0].status == SourceStatus.TIMEOUT

        assert gaz.circuit_breaker.state == CircuitState.OPEN

        # Sole source with open breaker -> FAILED + SKIPPED_CIRCUIT_OPEN in result.errors
        res_open = await searcher.search(
            "Acme",
            SearchOptions(sources=DataSources.GAZETTE, per_source_timeout=0.05),
        )
        assert res_open.search_status == SearchStatus.FAILED
        assert "gazette" in res_open.errors
        assert res_open.source_outcomes[0].status == SourceStatus.SKIPPED_CIRCUIT_OPEN

        # Mixed with healthy source -> PARTIAL + SKIPPED_CIRCUIT_OPEN still in result.errors
        res_mixed = await searcher.search(
            "Acme",
            SearchOptions(
                sources=DataSources.GAZETTE | DataSources.BAILII,
                per_source_timeout=0.05,
            ),
        )
        assert res_mixed.search_status == SearchStatus.PARTIAL
        assert len(res_mixed.legal_cases) == 1
        assert "gazette" in res_mixed.errors


async def test_unified_search_subcall_error_code_and_partial_status_consistency():
    """Verify CompaniesHouse/FCA sub-calls preserve ErrorCode and mark partial failures PARTIAL."""

    # 1. CompaniesHouse: companies succeeds, officers fails -> PARTIAL with error surfaced
    def ch_partial_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/search/companies":
            return httpx.Response(
                200,
                json={"items": [{"company_number": "00000001", "title": "Acme Ltd"}]},
            )
        return httpx.Response(503, text="officers unavailable")

    async with UnifiedSearch(companies_house_key="test-key") as searcher:
        searcher._clients[SourceId.COMPANIES_HOUSE] = CompaniesHouseClient(
            api_key="test-key",
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(ch_partial_handler),
        )
        res = await searcher.search(
            "Acme",
            SearchOptions(sources=DataSources.COMPANIES_HOUSE, include_officers=True),
        )
        assert len(res.companies) == 1
        assert "companies_house" in res.errors
        assert res.search_status == SearchStatus.PARTIAL

    # 2. CompaniesHouse: both sub-calls time out -> preserves TIMEOUT code & status
    def ch_timeout_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(504, text="gateway timeout")

    async with UnifiedSearch(companies_house_key="test-key") as searcher:
        searcher._clients[SourceId.COMPANIES_HOUSE] = CompaniesHouseClient(
            api_key="test-key",
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(ch_timeout_handler),
        )
        res = await searcher.search(
            "Acme",
            SearchOptions(sources=DataSources.COMPANIES_HOUSE, include_officers=True),
        )
        assert res.search_status == SearchStatus.FAILED
        assert res.source_outcomes[0].status == SourceStatus.TIMEOUT
        assert res.source_outcomes[0].error_code == ErrorCode.TIMEOUT

    # 3. FCA Register: firms succeeds + individuals fails -> PARTIAL; 401 -> AUTH_ERROR preserved
    def fca_partial_handler(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("type") == "firm":
            return httpx.Response(
                200,
                json={"Data": [{"FRN": "123456", "Organisation Name": "Acme Capital"}]},
            )
        return httpx.Response(503, text="individuals down")

    async with UnifiedSearch(fca_key="k", fca_email="a@b.com") as searcher:
        searcher._clients[SourceId.FCA_REGISTER] = FCARegisterClient(
            api_key="k",
            email="a@b.com",
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(fca_partial_handler),
        )
        res = await searcher.search(
            "Acme",
            SearchOptions(sources=DataSources.FCA_REGISTER, include_officers=True),
        )
        assert len(res.fca_firms) == 1
        assert "fca_register" in res.errors
        assert res.search_status == SearchStatus.PARTIAL

    def fca_auth_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    async with UnifiedSearch(fca_key="k", fca_email="a@b.com") as searcher:
        searcher._clients[SourceId.FCA_REGISTER] = FCARegisterClient(
            api_key="k",
            email="a@b.com",
            max_retries=0,
            sleeper=noop_sleep,
            transport=httpx.MockTransport(fca_auth_handler),
        )
        res = await searcher.search(
            "Acme",
            SearchOptions(sources=DataSources.FCA_REGISTER, include_officers=True),
        )
        assert res.search_status == SearchStatus.FAILED
        assert res.source_outcomes[0].error_code == ErrorCode.AUTH_ERROR


async def test_adapters_quote_dynamic_url_path_segments():
    """Verify dynamic path segments are URL-encoded to prevent path/query injection."""
    captured: list[httpx.Request] = []
    payload = "../admin?inject=1#frag"

    def record_handler(req: httpx.Request) -> httpx.Response:
        captured.append(req)
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(record_handler)

    async with CompaniesHouseClient(
        api_key="k", max_retries=0, sleeper=noop_sleep, transport=transport
    ) as ch:
        await ch.get_company(payload)
        await ch.get_company_officers(payload)
        await ch.get_officer_appointments(payload)
        await ch.get_company_filing_history(payload)
        await ch.get_disqualified_officer(payload)

    async with CompaniesHouseExtendedClient(
        api_key="k", max_retries=0, sleeper=noop_sleep, transport=transport
    ) as che:
        await che.get_disqualified_officer(payload)
        await che.get_company_pscs(payload)
        await che.get_company_charges(payload)
        await che.get_overseas_entity(payload)

    async with FCARegisterClient(
        api_key="k", email="e@x.com", max_retries=0, sleeper=noop_sleep, transport=transport
    ) as fca:
        await fca.get_firm(payload)
        await fca.get_firm_individuals(payload)
        await fca.get_firm_permissions(payload)
        await fca.get_firm_disciplinary_history(payload)
        await fca.get_individual(payload)

    async with CQCClient(max_retries=0, sleeper=noop_sleep, transport=transport) as cqc:
        await cqc.get_location(payload)
        await cqc.get_provider(payload)
        await cqc.get_provider_locations(payload)

    async with ContractsFinderClient(
        max_retries=0, sleeper=noop_sleep, transport=transport
    ) as cf:
        await cf.get_contract(payload)

    async with PoliceDataClient(
        max_retries=0, sleeper=noop_sleep, transport=transport
    ) as police:
        await police.get_crimes_at_location(51.5, -0.1, category=payload)

    assert len(captured) == 19
    for req in captured:
        assert "inject" not in req.url.params, f"Query injection leaked in {req.url}"
        raw_path = req.url.raw_path.decode("ascii")
        assert "%2F" in raw_path, f"Slash not percent-encoded in {raw_path}"
        assert "%3F" in raw_path, f"Question mark not percent-encoded in {raw_path}"
        assert "%23" in raw_path, f"Hash not percent-encoded in {raw_path}"
