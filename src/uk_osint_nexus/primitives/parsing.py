"""Pure parsing, normalization, validation, and escaping primitives (zero I/O)."""

import re
from datetime import date, datetime
from typing import Optional

# Official UK Gov (BS 7666) postcode pattern covering GIR 0AA and all standard formats.
_UK_POSTCODE_RE = re.compile(
    r"^(?:GIR\s?0AA|"
    r"(?:[A-PR-UWYZ][0-9][0-9]?|"
    r"[A-PR-UWYZ][A-HK-Y][0-9][0-9]?|"
    r"[A-PR-UWYZ][0-9][A-HJKPSTUW]|"
    r"[A-PR-UWYZ][A-HK-Y][0-9][ABEHMNPRVWXY])\s?[0-9][ABD-HJLNP-UW-Z]{2})$"
)

# UK vehicle registration number formats (current, prefix, suffix, dateless, NI).
# Explicitly excludes pure-letter words and pure-digit strings.
_UK_VRM_PATTERNS = (
    re.compile(r"^[A-Z]{2}\d{2}[A-Z]{3}$"),  # Current: AB12CDE
    re.compile(r"^[A-Z]\d{1,3}[A-Z]{3}$"),  # Prefix: A123BCD
    re.compile(r"^[A-Z]{3}\d{1,3}[A-Z]$"),  # Suffix: ABC123D
    re.compile(r"^[A-Z]{1,3}\d{1,4}$"),     # Dateless / NI: AB1234, ABC1234
    re.compile(r"^\d{1,4}[A-Z]{1,3}$"),     # Reversed dateless: 1234AB
)

# UK Companies House registration numbers: 8 digits or 2-letter prefix + 6 digits.
_UK_COMPANY_NUMBER_RE = re.compile(r"^(?:\d{6,8}|[A-Z]{2}\d{6})$")

# Fractional-second ISO datetime normalizer (truncates >6 fractional digits cleanly).
_ISO_FRAC_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})\.(\d+)(.*)$")

_NAMED_DATE_RE = re.compile(r"\b(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b")
_YEAR_BRACKET_RE = re.compile(r"[\[\(](\d{4})[\]\)]")


def parse_date(
    value: Optional[str],
    *,
    allow_year_fallback: bool = False,
) -> Optional[date]:
    """Parse common UK government API date strings into a ``date`` object.

    Supported formats:
    - ISO date or datetime: ``YYYY-MM-DD``, ``YYYY-MM-DDTHH:MM:SS[.fff][Z|+00:00]``
    - Dot-separated MOT format: ``YYYY.MM.DD``
    - UK slash format: ``DD/MM/YYYY``
    - Named month format: ``15 January 2024`` / ``15 Jan 2024``
    - Optional citation year fallback (when ``allow_year_fallback=True``): ``[2024]`` / ``(2024)``
    """
    if not value or not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    # 1. ISO date / datetime prefix (YYYY-MM-DD or YYYY-MM-DDT...)
    iso_candidate = text.split("T", 1)[0].split(" ", 1)[0]
    if len(iso_candidate) == 10 and iso_candidate[4] == "-" and iso_candidate[7] == "-":
        try:
            return date.fromisoformat(iso_candidate)
        except ValueError:
            pass

    # 2. Dot-separated format (MOT History API: YYYY.MM.DD or YYYY.MM.DD HH:MM:SS)
    if len(iso_candidate) == 10 and iso_candidate[4] == "." and iso_candidate[7] == ".":
        try:
            return date.fromisoformat(iso_candidate.replace(".", "-"))
        except ValueError:
            pass

    # 3. UK slash format DD/MM/YYYY (exact or embedded)
    slash_match = _SLASH_DATE_RE.search(text)
    if slash_match:
        try:
            day_s, month_s, year_s = slash_match.group(1).split("/")
            return date(int(year_s), int(month_s), int(day_s))
        except ValueError:
            pass

    # 4. Named month formats (e.g. "15 January 2024", "15 Jan 2024")
    named_match = _NAMED_DATE_RE.search(text)
    if named_match:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(named_match.group(1), fmt).date()
            except ValueError:
                continue

    # 5. Full ISO datetime fallback
    dt = parse_datetime(text)
    if dt is not None:
        return dt.date()

    # 6. Optional year-only fallback (e.g., BAILII citations "[2024] UKSC 1")
    if allow_year_fallback:
        year_match = _YEAR_BRACKET_RE.search(text)
        if year_match:
            try:
                year = int(year_match.group(1))
                if 1000 <= year <= 9999:
                    return date(year, 1, 1)
            except ValueError:
                pass

    return None


def parse_datetime(value: Optional[str]) -> Optional[datetime]:
    """Parse ISO-8601 datetime strings including ``Z`` and >6 fractional digits."""
    if not value or not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"

    frac_match = _ISO_FRAC_RE.match(text)
    if frac_match:
        prefix, frac, suffix = frac_match.groups()
        # Python's fromisoformat in 3.10 expects 3 or 6 fractional digits
        frac_padded = frac[:6].ljust(6, "0")
        text = f"{prefix}.{frac_padded}{suffix}"

    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def parse_int(value: object, default: Optional[int] = None) -> Optional[int]:
    """Safely parse an integer without raising."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return default
        try:
            return int(cleaned)
        except ValueError:
            try:
                return int(float(cleaned))
            except ValueError:
                return default
    return default


def parse_float(value: object, default: Optional[float] = None) -> Optional[float]:
    """Safely parse a float without raising."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").lstrip("£$€")
        if not cleaned:
            return default
        try:
            return float(cleaned)
        except ValueError:
            return default
    return default


def as_dict(value: object) -> dict[str, object]:
    """Return ``value`` if it is a ``dict``, otherwise an empty ``dict``."""
    return value if isinstance(value, dict) else {}


def as_list(value: object) -> list[object]:
    """Return ``value`` if it is a ``list``, otherwise an empty ``list``."""
    return value if isinstance(value, list) else []


def normalize_postcode(value: str) -> str:
    """Normalize a UK postcode to uppercase canonical spacing (e.g. ``SW1A 1AA``)."""
    compact = re.sub(r"\s+", "", value.strip().upper())
    if len(compact) >= 5:
        return f"{compact[:-3]} {compact[-3:]}"
    return compact


def is_uk_postcode(value: str) -> bool:
    """Return True iff ``value`` matches a valid UK postcode structure."""
    if not value or not isinstance(value, str):
        return False
    compact = re.sub(r"\s+", "", value.strip().upper())
    if not (5 <= len(compact) <= 7):
        return False
    return bool(_UK_POSTCODE_RE.match(compact))


def normalize_registration(value: str) -> str:
    """Normalize a UK vehicle registration (uppercase, no whitespace)."""
    return re.sub(r"\s+", "", value.strip().upper())


def is_uk_vehicle_registration(value: str) -> bool:
    """Return True iff ``value`` matches a plausible UK vehicle registration."""
    if not value or not isinstance(value, str):
        return False
    compact = normalize_registration(value)
    if not (2 <= len(compact) <= 8) or not compact.isalnum():
        return False
    if is_uk_postcode(value):
        # Postcodes like "M1 1AE" or "SW1A 1AA" should not be treated as VRMs.
        return False
    return any(pattern.match(compact) for pattern in _UK_VRM_PATTERNS)


def normalize_company_number(value: str) -> str:
    """Normalize a UK Companies House number (uppercase, zero-padded to 8 chars if digits)."""
    compact = re.sub(r"\s+", "", value.strip().upper())
    if compact.isdigit():
        return compact.zfill(8)
    return compact


def is_uk_company_number(value: str) -> bool:
    """Return True iff ``value`` matches a UK company registration number."""
    if not value or not isinstance(value, str):
        return False
    compact = re.sub(r"\s+", "", value.strip().upper())
    return bool(_UK_COMPANY_NUMBER_RE.match(compact))


_SPARQL_ESCAPES: dict[str, str] = {
    "\\": "\\\\",
    '"': '\\"',
    "'": "\\'",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
}


def escape_sparql_literal(value: str) -> str:
    """Escape a string for safe inclusion inside double-quoted SPARQL string literals."""
    parts: list[str] = []
    for ch in value:
        escaped = _SPARQL_ESCAPES.get(ch)
        if escaped is not None:
            parts.append(escaped)
        elif ord(ch) < 0x20:
            parts.append(f"\\u{ord(ch):04x}")
        else:
            parts.append(ch)
    return "".join(parts)


def split_person_name(query: str) -> tuple[str, Optional[str]]:
    """Split a person query into ``(surname, forenames)``."""
    parts = query.strip().split()
    if len(parts) >= 2:
        return parts[-1], " ".join(parts[:-1])
    return query.strip(), None
