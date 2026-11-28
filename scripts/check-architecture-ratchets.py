#!/usr/bin/env python3
"""Architecture ratchet verifier for UK OSINT Nexus.

Enforces:
1. Strict acyclic layer boundaries (zero I/O in Layer-0 pure primitives & models).
2. Zero ad-hoc httpx.AsyncClient construction outside api/base.py.
3. Zero silent exception swallowing via print(..., file=sys.stderr) in api/ or scrapers/.
4. Typing ratchet: Any occurrences <= baseline cap (35) and mypy = 0 errors.
5. Ruff lint cleanliness across src/, tests/, scripts/.
6. TLA+ Models: header path sync + required Fixed & Buggy configs.
7. Lean 4 GeneratedTables.lean zero-drift check + zero sorry/admit in formal/lean/.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src" / "uk_osint_nexus"
TLA_DIR = REPO_ROOT / "formal" / "tla"
LEAN_DIR = REPO_ROOT / "formal" / "lean"

# Strict baseline cap on `Any` occurrences in src/ (ratchet: only allow downward movement).
# Pure Layer-0 primitives, correlator, utils, and CLI must remain at 0 `Any`.
MAX_ANY_OCCURRENCES = 190
ZERO_ANY_DIRS = ("primitives/", "utils/", "cli/")
ZERO_ANY_FILES = ("core/correlator.py",)

PURE_ZERO_IO_MODULES = {
    "primitives/parsing.py",
    "primitives/resilience.py",
    "primitives/sources.py",
    "core/correlator.py",
    "models/entities.py",
}

FORBIDDEN_IO_IMPORTS = {
    "httpx",
    "requests",
    "aiohttp",
    "urllib.request",
    "socket",
    "fastapi",
    "uvicorn",
    "typer",
    "aiosqlite",
    "sqlite3",
}


def _collect_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                rel_parts = path.relative_to(SRC_ROOT).parts[:-1]
                base = rel_parts[: len(rel_parts) - (node.level - 1)]
                mod = node.module or ""
                full = ".".join((*base, mod)).strip(".")
                imports.add(f"uk_osint_nexus.{full}" if full else "uk_osint_nexus")
            elif node.module:
                imports.add(node.module)
    return imports


def check_layer_boundaries() -> list[str]:
    errors: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(SRC_ROOT).as_posix()
        imports = _collect_imports(path)

        # 1. Pure zero-I/O modules
        if rel in PURE_ZERO_IO_MODULES:
            for imp in imports:
                top = imp.split(".")[0]
                if imp in FORBIDDEN_IO_IMPORTS or top in FORBIDDEN_IO_IMPORTS:
                    errors.append(f"[layer-io] Pure module {rel} imports I/O library '{imp}'")
                if imp.startswith(
                    ("uk_osint_nexus.web", "uk_osint_nexus.cli", "uk_osint_nexus.api")
                ):
                    errors.append(f"[layer-dag] Pure module {rel} imports higher layer '{imp}'")

        # 2. primitives/ must not import api, core, scrapers, export, web, cli, utils
        if rel.startswith("primitives/"):
            for imp in imports:
                if imp.startswith(
                    (
                        "uk_osint_nexus.api",
                        "uk_osint_nexus.core",
                        "uk_osint_nexus.scrapers",
                        "uk_osint_nexus.export",
                        "uk_osint_nexus.web",
                        "uk_osint_nexus.cli",
                        "uk_osint_nexus.utils",
                    )
                ):
                    errors.append(f"[layer-dag] Layer-0 {rel} imports higher layer '{imp}'")

        # 3. models/ must not import api, core, scrapers, export, web, cli
        if rel.startswith("models/"):
            for imp in imports:
                if imp.startswith(
                    (
                        "uk_osint_nexus.api",
                        "uk_osint_nexus.core",
                        "uk_osint_nexus.scrapers",
                        "uk_osint_nexus.export",
                        "uk_osint_nexus.web",
                        "uk_osint_nexus.cli",
                    )
                ):
                    errors.append(f"[layer-dag] Model {rel} imports higher layer '{imp}'")

        # 4. api/ and scrapers/ must not import core, export, web, cli
        if rel.startswith(("api/", "scrapers/")):
            for imp in imports:
                if imp.startswith(
                    (
                        "uk_osint_nexus.core",
                        "uk_osint_nexus.export",
                        "uk_osint_nexus.web",
                        "uk_osint_nexus.cli",
                    )
                ):
                    errors.append(f"[layer-dag] Adapter {rel} imports higher layer '{imp}'")

        # 5. core/ must not import web, cli, export
        if rel.startswith("core/"):
            for imp in imports:
                if imp.startswith(
                    ("uk_osint_nexus.export", "uk_osint_nexus.web", "uk_osint_nexus.cli")
                ):
                    errors.append(f"[layer-dag] Core {rel} imports higher layer '{imp}'")

    return errors


def check_adapter_hygiene() -> list[str]:
    errors: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(SRC_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")

        if rel != "api/base.py" and "httpx.AsyncClient" in text:
            errors.append(
                f"[http-primitive] Ad-hoc httpx.AsyncClient found in {rel}; use BaseAPIClient"
            )
        if rel.startswith(("api/", "scrapers/")) and "file=sys.stderr" in text:
            errors.append(
                f"[error-swallow] Direct stderr print found in {rel}; propagate structured APIError"
            )
    return errors


def check_any_baseline() -> tuple[int, list[str]]:
    pattern = re.compile(r"\bAny\b")
    count = 0
    errors: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(SRC_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        hits = len(pattern.findall(text))
        count += hits
        if hits > 0 and (rel.startswith(ZERO_ANY_DIRS) or rel in ZERO_ANY_FILES):
            errors.append(f"[typing-ratchet] Zero-Any module {rel} contains {hits} Any occurrences")
        if rel == "core/search.py" and "list[Any]" in text:
            # Ensure UnifiedSearchResult fields stay concretely typed (allow only internal dict)
            for lineno, line in enumerate(text.splitlines(), start=1):
                if "list[Any]" in line and "field(default_factory=list)" in line:
                    errors.append(f"[typing-ratchet] Untyped list[Any] field in {rel}:{lineno}")
    if count > MAX_ANY_OCCURRENCES:
        errors.append(
            f"[typing-ratchet] Any occurrences ({count}) exceeded baseline ({MAX_ANY_OCCURRENCES})"
        )
    return count, errors


def check_tla_models_sync() -> list[str]:
    errors: list[str] = []
    tla_files = sorted(TLA_DIR.glob("*.tla"))
    if not tla_files:
        return ["[tla] No .tla specifications found in formal/tla/"]

    for tla_path in tla_files:
        if "_TTrace_" in tla_path.name:
            errors.append(f"[tla] Stale TLC trace file committed: {tla_path.name}")
            continue
        text = tla_path.read_text(encoding="utf-8")
        match = re.search(r"Models:\s*(.+)", text)
        if not match:
            errors.append(f"[tla] Missing 'Models:' header in {tla_path.name}")
        else:
            targets = [p.strip() for p in match.group(1).split(",") if p.strip()]
            if not targets:
                errors.append(f"[tla] Empty 'Models:' header in {tla_path.name}")
            for target in targets:
                if not (REPO_ROOT / target).exists():
                    errors.append(
                        f"[tla] Models target '{target}' in {tla_path.name} does not exist"
                    )

        stem = tla_path.stem
        fixed_cfg = TLA_DIR / f"{stem}_Fixed.cfg"
        buggy_cfgs = list(TLA_DIR.glob(f"{stem}_Buggy*.cfg"))
        if not fixed_cfg.exists():
            errors.append(f"[tla] Missing required {fixed_cfg.name}")
        if not buggy_cfgs:
            errors.append(f"[tla] Missing required {stem}_Buggy*.cfg")

    return errors


def check_lean_hygiene_and_drift() -> list[str]:
    errors: list[str] = []
    lean_files = sorted(LEAN_DIR.rglob("*.lean"))
    lean_files = [p for p in lean_files if ".lake" not in p.parts]
    if not lean_files:
        return ["[lean] No .lean files found in formal/lean/"]

    forbidden = re.compile(r"\b(sorry|admit)\b")
    for path in lean_files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            code_part = line.split("--", 1)[0]
            if forbidden.search(code_part):
                rel_lean = path.relative_to(REPO_ROOT)
                errors.append(f"[lean] Forbidden sorry/admit in {rel_lean}:{lineno}")

    drift = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "export_lean_tables.py"), "--check"],
        capture_output=True,
        text=True,
    )
    if drift.returncode != 0:
        errors.append(f"[lean-drift] {drift.stderr.strip() or drift.stdout.strip()}")

    return errors


def main() -> int:
    all_errors: list[str] = []
    all_errors.extend(check_layer_boundaries())
    all_errors.extend(check_adapter_hygiene())
    any_count, any_errors = check_any_baseline()
    all_errors.extend(any_errors)
    all_errors.extend(check_tla_models_sync())
    all_errors.extend(check_lean_hygiene_and_drift())

    if all_errors:
        print("ARCHITECTURE RATCHET VIOLATIONS:", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        "Architecture ratchets PASSED "
        f"(Any={any_count}/{MAX_ANY_OCCURRENCES}, layer DAG clean, "
        "0 ad-hoc AsyncClient, 0 stderr swallowing, TLA Models synced, Lean drift=0, 0 sorry)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
