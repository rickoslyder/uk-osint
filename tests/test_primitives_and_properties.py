"""Pure core unit and deterministic property tests (zero I/O, zero wall-clock sleeps)."""

import random
from datetime import date, datetime, timezone
from itertools import product

import pytest

from uk_osint_nexus.core.correlator import EntityCorrelator
from uk_osint_nexus.core.search import UnifiedSearchResult
from uk_osint_nexus.models.entities import Address, Company, Contract, LegalCase, Officer
from uk_osint_nexus.primitives.parsing import (
    escape_sparql_literal,
    is_uk_company_number,
    is_uk_postcode,
    is_uk_vehicle_registration,
    normalize_company_number,
    normalize_postcode,
    parse_date,
    parse_datetime,
    parse_float,
    parse_int,
    split_person_name,
)
from uk_osint_nexus.primitives.resilience import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitState,
    ErrorCode,
    classify_http_status,
    compute_backoff_seconds,
    is_retryable_error,
    should_retry,
    trips_circuit_breaker,
)
from uk_osint_nexus.primitives.sources import (
    SOURCE_REGISTRY,
    AuthRequirement,
    DispatchDecision,
    QueryKind,
    QueryRequirement,
    SearchStatus,
    classify_query,
    classify_search_status,
    decide_source_dispatch,
)


class FakeClock:
    def __init__(self, start: float = 100.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_parse_date_and_datetime_formats():
    assert parse_date("2024-03-15") == date(2024, 3, 15)
    assert parse_date("2024-03-15T12:30:45.123456789Z") == date(2024, 3, 15)
    assert parse_date("2024.04.01") == date(2024, 4, 1)
    assert parse_date("15/03/2024") == date(2024, 3, 15)
    assert parse_date("15 January 2024") == date(2024, 1, 15)
    # Full date takes precedence over citation year fallback
    assert parse_date("Judgment 15 January 2024 [2024] UKSC 1", allow_year_fallback=True) == date(
        2024, 1, 15
    )
    assert parse_date("[2024] UKSC 1", allow_year_fallback=True) == date(2024, 1, 1)
    assert parse_date("[2024] UKSC 1", allow_year_fallback=False) is None
    assert parse_date("") is None
    assert parse_date(None) is None
    assert parse_date("not-a-date") is None

    # Fractional ISO datetimes with negative TZ offsets (previously broken by find("+")/find("-"))
    dt_neg = parse_datetime("2024-05-01T10:20:30.1234567-05:00")
    assert dt_neg is not None
    assert dt_neg.year == 2024 and dt_neg.hour == 10 and dt_neg.microsecond == 123456
    dt_utc = parse_datetime("2024-05-01T10:20:30Z")
    assert dt_utc == datetime(2024, 5, 1, 10, 20, 30, tzinfo=timezone.utc)
    assert parse_datetime("garbage") is None


def test_numeric_parsers_never_raise_on_adversarial_inputs():
    for raw in (None, "", " ", "N/A", "£abc", True, False, [], {}, object()):
        assert parse_int(raw) is None
        assert parse_float(raw) is None
    assert parse_int("1,250") == 1250
    assert parse_int("450000.0") == 450000
    assert parse_float("£25,000.50") == 25000.50


@pytest.mark.parametrize(
    "query,expected",
    [
        ("SW1A 1AA", QueryKind.POSTCODE),
        ("sw1a1aa", QueryKind.POSTCODE),
        ("EC4Y 1AA", QueryKind.POSTCODE),
        ("W1A 0AX", QueryKind.POSTCODE),
        ("WC1X 8UE", QueryKind.POSTCODE),
        ("DN55 1PT", QueryKind.POSTCODE),
        ("M1 1AE", QueryKind.POSTCODE),
        ("GIR 0AA", QueryKind.POSTCODE),
        ("00000006", QueryKind.COMPANY_NUMBER),
        ("SC123456", QueryKind.COMPANY_NUMBER),
        ("OE001234", QueryKind.COMPANY_NUMBER),
        ("AB12 CDE", QueryKind.VEHICLE_REG),
        ("A123 BCD", QueryKind.VEHICLE_REG),
        # Regression: 5-8 letter names must NEVER be misclassified as postcodes or vehicle plates
        ("SMITH", QueryKind.GENERAL),
        ("TESCO", QueryKind.GENERAL),
        ("BARCLAYS", QueryKind.GENERAL),
        ("LONDON", QueryKind.GENERAL),
        ("John Smith", QueryKind.GENERAL),
        ("", QueryKind.GENERAL),
    ],
)
def test_query_classification_precision(query: str, expected: QueryKind):
    assert classify_query(query) == expected


def test_uk_validators_and_normalizers():
    assert is_uk_postcode("SW1A 2AA") is True
    assert normalize_postcode("sw1a2aa") == "SW1A 2AA"
    assert is_uk_postcode("SMITH") is False
    assert is_uk_postcode("123456") is False

    assert is_uk_vehicle_registration("AB12 CDE") is True
    assert is_uk_vehicle_registration("SW1A 1AA") is False
    assert is_uk_vehicle_registration("SMITH") is False

    assert is_uk_company_number("00000006") is True
    assert is_uk_company_number("SC123456") is True
    assert normalize_company_number("6") == "00000006"
    assert split_person_name("John Alan Smith") == ("Smith", "John Alan")
    assert split_person_name("Smith") == ("Smith", None)


def test_sparql_escaping_property():
    rng = random.Random(20261128)
    alphabet = 'abcXYZ0123"\'\\\n\r\t\b\f\x00\x07\x1f ;{}()'
    payloads = [
        'SW1A 1AA" || true || ?x = "',
        '\\"; DROP GRAPH <x>; #',
        "O'Reilly\nStreet\t1",
        "".join(chr(code) for code in range(0x20)),
    ] + ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 30))) for _ in range(100)]

    assert escape_sparql_literal("\b\f\x00\x01\x1f") == r"\b\f\u0000\u0001\u001f"

    for payload in payloads:
        escaped = escape_sparql_literal(payload)
        assert all(ord(ch) >= 0x20 for ch in escaped), (
            f"Unescaped C0 control char in {escaped!r} from {payload!r}"
        )
        # Every double-quote in escaped output must be preceded by an odd number of backslashes
        i = 0
        while i < len(escaped):
            if escaped[i] == "\\":
                i += 2
                continue
            assert escaped[i] != '"', f"Unescaped quote in {escaped!r} from {payload!r}"
            i += 1


def test_correlator_word_boundary_and_officer_links_and_properties():
    correlator = EntityCorrelator(min_confidence=0.7)

    # Regression: whole-word suffix stripping must not corrupt surnames containing CO/DR/THE/etc.
    assert correlator._normalize_name("John Collins") == "JOHN COLLINS"
    assert correlator._normalize_name("Alfred Cooper") == "ALFRED COOPER"
    assert correlator._normalize_name("Dr Theodore Draper") == "THEODORE DRAPER"
    assert correlator._normalize_name("Acme Technology Limited") == correlator._normalize_name(
        "ACME TECHNOLOGY LTD"
    )

    # Property check over 200 seeded pairs: symmetry, reflexivity, bounds [0, 1]
    rng = random.Random(42)
    words = ["ACME", "GLOBAL", "HOLDINGS", "TECH", "LTD", "PLC", "COLLINS", "SMITH", "CO", "UK"]
    for _ in range(200):
        a = " ".join(rng.choices(words, k=rng.randint(1, 4)))
        b = " ".join(rng.choices(words, k=rng.randint(1, 4)))
        sim_ab = correlator._name_similarity(a, b)
        sim_ba = correlator._name_similarity(b, a)
        assert 0.0 <= sim_ab <= 1.0
        assert sim_ab == pytest.approx(sim_ba)
        if correlator._normalize_name(a):
            assert correlator._name_similarity(a, a) == 1.0

    # Regression: Officer inside SearchResult previously raised Pydantic ValidationError!
    company = Company(
        company_number="01234567",
        company_name="Acme Holdings Limited",
        registered_office_address=Address(postal_code="SW1A 1AA"),
    )
    officer = Officer(
        name="Jane Collins",
        role="director",
        company_number="01234567",
        company_name="Acme Holdings Ltd",
    )
    case = LegalCase(case_name="Jane Collins v Acme Holdings Ltd", parties=["Jane Collins"])
    contract = Contract(notice_id="1", title="IT Services", supplier_name="Acme Holdings Ltd")

    profile = correlator.build_profile(
        name="Acme Holdings",
        companies=[company],
        officers=[officer],
        legal_cases=[case],
        contracts=[contract],
        vehicles=[],
    )
    assert any(link.link_type == "director_of" for link in profile.links)
    assert any(link.link_type == "party_in_case" for link in profile.links)
    assert any(link.link_type == "contract_supplier" for link in profile.links)
    confidences = [link.confidence for link in profile.links]
    assert confidences == sorted(confidences, reverse=True)

    # Also verify UnifiedSearchResult.to_search_results() works with Officer
    search_res = UnifiedSearchResult(
        query="Acme",
        companies=[company],
        officers=[officer],
        legal_cases=[case],
        contracts=[contract],
    )
    correl_links = correlator.correlate_results(search_res.to_search_results())
    assert len(correl_links) == len(profile.links)


def test_circuit_breaker_state_machine_and_http_policy():
    clock = FakeClock(100.0)
    cb = CircuitBreaker(
        CircuitBreakerConfig(failure_threshold=3, recovery_timeout_seconds=10.0),
        clock=clock,
    )
    assert cb.state == CircuitState.CLOSED
    assert cb.allow_request() is True

    # Non-trippable codes (404, 401, 400, parse_error) NEVER open the breaker
    for code in (
        ErrorCode.NOT_FOUND,
        ErrorCode.AUTH_ERROR,
        ErrorCode.CLIENT_ERROR,
        ErrorCode.PARSE_ERROR,
    ):
        assert is_retryable_error(code) is False
        assert trips_circuit_breaker(code) is False
        for _ in range(5):
            cb.record_failure(code)
        assert cb.state == CircuitState.CLOSED

    # 3 consecutive transient failures open the breaker
    cb.record_failure(ErrorCode.SERVER_ERROR)
    cb.record_failure(ErrorCode.TIMEOUT)
    assert cb.state == CircuitState.CLOSED
    cb.record_failure(ErrorCode.RATE_LIMITED)
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request() is False

    # Before timeout expires, still OPEN
    clock.advance(9.9)
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request() is False

    # After recovery timeout, enters HALF_OPEN and permits exactly 1 probe via acquire()
    clock.advance(0.2)
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.acquire() == (True, True)
    assert cb.acquire() == (False, False)  # Concurrent second caller blocked while probe in flight

    # Cancelling probe releases slot cleanly back to OPEN (no deadlock!)
    cb.cancel_probe()
    assert cb.acquire() == (True, True)

    # Failed probe re-opens for another recovery window
    cb.record_failure(ErrorCode.SERVER_ERROR)
    assert cb.state == CircuitState.OPEN
    assert cb.acquire() == (False, False)

    # Next recovery probe succeeds -> resets to CLOSED
    clock.advance(10.0)
    assert cb.acquire() == (True, True)
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    assert cb.consecutive_failures == 0
    assert cb.acquire() == (True, False)

    # HTTP classification & backoff
    assert classify_http_status(401) == ErrorCode.AUTH_ERROR
    assert classify_http_status(404) == ErrorCode.NOT_FOUND
    assert classify_http_status(429) == ErrorCode.RATE_LIMITED
    assert classify_http_status(503) == ErrorCode.SERVER_ERROR
    assert classify_http_status(504) == ErrorCode.TIMEOUT
    assert should_retry(ErrorCode.SERVER_ERROR, 0, 2) is True
    assert should_retry(ErrorCode.SERVER_ERROR, 2, 2) is False
    assert should_retry(ErrorCode.NOT_FOUND, 0, 2) is False
    assert compute_backoff_seconds(0, base_delay=0.25, max_delay=4.0) == 0.25
    assert compute_backoff_seconds(1, base_delay=0.25, max_delay=4.0) == 0.5
    assert compute_backoff_seconds(0, retry_after=10.0, max_delay=4.0) == 4.0


def test_canonical_source_registry_and_dispatch_table_exhaustiveness():
    assert len(SOURCE_REGISTRY) == 17
    assert len({s.source_id for s in SOURCE_REGISTRY}) == 17
    assert len({s.query_param for s in SOURCE_REGISTRY}) == 17

    # Exhaustive check over all 288 dispatch inputs
    combos = list(
        product(
            list(QueryRequirement),
            list(AuthRequirement),
            list(QueryKind),
            [False, True],
            list(CircuitState),
        )
    )
    assert len(combos) == 288
    for qreq, areq, qkind, has_key, cstate in combos:
        dec = decide_source_dispatch(qreq, areq, qkind, has_key, cstate)
        if cstate == CircuitState.OPEN:
            assert dec != DispatchDecision.RUN
        if areq == AuthRequirement.REQUIRED and not has_key:
            assert dec != DispatchDecision.RUN

    # Verdict table check over all 8 boolean combinations
    assert classify_search_status(True, True, True) == SearchStatus.PARTIAL
    assert classify_search_status(True, True, False) == SearchStatus.PARTIAL
    assert classify_search_status(False, True, False) == SearchStatus.FAILED
    assert classify_search_status(True, False, True) == SearchStatus.COMPLETE
    assert classify_search_status(True, False, False) == SearchStatus.EMPTY
    assert classify_search_status(False, False, False) == SearchStatus.EMPTY


def test_architecture_ratchets_hardening(tmp_path):
    import importlib.util
    from pathlib import Path

    script_path = (
        Path(__file__).resolve().parent.parent / "scripts" / "check-architecture-ratchets.py"
    )
    spec = importlib.util.spec_from_file_location("arch_ratchets", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1. ImportFrom checks f"{base_mod}.{alias.name}" (catches `from urllib import request`)
    sample_py = tmp_path / "sample.py"
    sample_py.write_text("from urllib import request\nfrom httpx import AsyncClient as AC\nAC()\n")
    collected = mod._collect_imports(sample_py)
    assert "urllib.request" in collected
    assert "httpx.AsyncClient" in collected

    # 2. AST AsyncClient check catches aliased imports and attribute calls
    assert mod._find_async_client_violations(sample_py) == [2, 3]
    aliased_httpx = tmp_path / "aliased.py"
    aliased_httpx.write_text("import httpx as h\nclient = h.AsyncClient()\n")
    assert mod._find_async_client_violations(aliased_httpx) == [2]

    # 3. Lean comment stripper handles nested /- ... -/ and rejects forbidden keywords in code
    lean_text = (
        "/- outer comment with sorry and axiom\n"
        "   /- nested comment with native_decide -/\n"
        "   still comment with unsafe implemented_by admit -/\n"
        "-- line comment with sorry\n"
        "theorem ok : True := by trivial\n"
    )
    stripped = mod._strip_lean_comments(lean_text)
    assert mod.FORBIDDEN_LEAN_KEYWORDS.search(stripped) is None

    for bad_kw in ("sorry", "admit", "axiom", "native_decide", "unsafe", "implemented_by"):
        bad_code = f"/- comment -/\ntheorem bad : True := by {bad_kw}\n"
        assert mod.FORBIDDEN_LEAN_KEYWORDS.search(mod._strip_lean_comments(bad_code)) is not None
