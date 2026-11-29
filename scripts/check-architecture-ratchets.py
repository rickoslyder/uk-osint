#!/usr/bin/env python3
"""Architecture ratchet verifier for UK OSINT Nexus.

Enforces:
1. Strict acyclic layer boundaries (zero I/O in Layer-0 pure primitives & models),
   checking both module imports and ``from base import sub`` aliases.
2. Zero ad-hoc httpx.AsyncClient construction outside api/base.py (AST-enforced).
3. Zero silent exception swallowing via print(..., file=sys.stderr) in api/ or scrapers/.
4. Typing ratchet: Any occurrences <= baseline cap (190) and 0 Any in Layer-0/utils/cli/correlator.
5. TLA+ Models: header path sync + required Fixed & Buggy configs with expected violated invariants.
6. Lean 4 GeneratedTables.lean zero-drift check, comment-stripped static ban on
   sorry/admit/axiom/native_decide/unsafe/implemented_by, and dynamic ``#print axioms`` audit.
"""

from __future__ import annotations

import argparse
import ast
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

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

FORBIDDEN_LEAN_KEYWORDS = re.compile(
    r"\b(sorry|admit|axiom|native_decide|unsafe|implemented_by)\b"
)
LEAN_THEOREM_RE = re.compile(r"(?m)^\s*theorem\s+([A-Za-z0-9_']+)\b")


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
                trim = max(0, len(rel_parts) - (node.level - 1))
                base = rel_parts[:trim]
                mod = node.module or ""
                full = ".".join((*base, mod)).strip(".")
                base_mod = f"uk_osint_nexus.{full}" if full else "uk_osint_nexus"
            else:
                base_mod = node.module or ""

            if base_mod:
                imports.add(base_mod)
                for alias in node.names:
                    if alias.name != "*":
                        imports.add(f"{base_mod}.{alias.name}")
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


def _find_async_client_violations(path: Path) -> list[int]:
    """Return line numbers of ad-hoc AsyncClient imports/references/calls via AST."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    async_client_aliases: set[str] = {"AsyncClient"}
    lines: set[int] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "httpx" or mod.startswith("httpx."):
                for alias in node.names:
                    if alias.name == "AsyncClient":
                        lines.add(node.lineno)
                        async_client_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.Attribute) and node.attr == "AsyncClient":
            lines.add(node.lineno)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in async_client_aliases:
                lines.add(node.lineno)
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "AsyncClient":
                lines.add(node.lineno)
    return sorted(lines)


def check_adapter_hygiene() -> list[str]:
    errors: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(SRC_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")

        if rel != "api/base.py":
            for lineno in _find_async_client_violations(path):
                errors.append(
                    f"[http-primitive] Ad-hoc AsyncClient usage in {rel}:{lineno}; "
                    "use BaseAPIClient"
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
        buggy_cfgs = sorted(TLA_DIR.glob(f"{stem}_Buggy*.cfg"))
        if not fixed_cfg.exists():
            errors.append(f"[tla] Missing required {fixed_cfg.name}")
        if not buggy_cfgs:
            errors.append(f"[tla] Missing required {stem}_Buggy*.cfg")
        for buggy_cfg in buggy_cfgs:
            cfg_text = buggy_cfg.read_text(encoding="utf-8")
            inv_match = re.search(
                r"(?m)^\\\*\s*EXPECTED_VIOLATED_INVARIANT:\s*([A-Za-z0-9_]+)\s*$",
                cfg_text,
            )
            if not inv_match:
                errors.append(
                    f"[tla] {buggy_cfg.name} missing '\\* EXPECTED_VIOLATED_INVARIANT: <Name>'"
                )
            else:
                expected_inv = inv_match.group(1)
                if not re.search(rf"(?m)^\s*{re.escape(expected_inv)}\s*$", cfg_text):
                    errors.append(
                        f"[tla] {buggy_cfg.name} expects invariant '{expected_inv}' "
                        "not listed in its INVARIANTS block"
                    )

    return errors


def _strip_lean_comments(text: str) -> str:
    """Strip Lean 4 ``--`` line comments and nested ``/- ... -/`` block comments.

    Preserves newline positions so line numbers in error diagnostics remain exact.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    block_depth = 0
    in_string = False

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                out.append("  ")
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                out.append("  ")
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "-" and nxt == "-":
            # Line comment: consume until newline
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and nxt == "-":
            block_depth = 1
            out.append("  ")
            i += 2
        else:
            out.append(ch)
            i += 1

    return "".join(out)


def _find_lake_binary() -> Optional[str]:
    found = shutil.which("lake")
    if found:
        return found
    elan_lake = Path.home() / ".elan" / "bin" / "lake"
    if elan_lake.is_file() and elan_lake.stat().st_mode & 0o111:
        return str(elan_lake)
    return None


def _check_lean_axioms(require_lean_axioms: bool) -> tuple[str, list[str]]:
    theorems_path = LEAN_DIR / "OsintProofs" / "Theorems.lean"
    if not theorems_path.exists():
        return "missing", ["[lean-axioms] Missing formal/lean/OsintProofs/Theorems.lean"]

    stripped = _strip_lean_comments(theorems_path.read_text(encoding="utf-8"))
    theorems = LEAN_THEOREM_RE.findall(stripped)
    if not theorems:
        return "0", ["[lean-axioms] No theorems found in formal/lean/OsintProofs/Theorems.lean"]

    lake_bin = _find_lake_binary()
    if lake_bin is None:
        if require_lean_axioms:
            return "missing-lake", [
                "[lean-axioms] 'lake' binary not found; cannot execute #print axioms audit"
            ]
        return "skipped(no-lake)", []

    script = (
        "import OsintProofs.Theorems\n"
        + "\n".join(f"#print axioms OsintProofs.{thm}" for thm in theorems)
        + "\n"
    )
    proc = subprocess.run(
        [lake_bin, "env", "lean", "--stdin"],
        cwd=str(LEAN_DIR),
        input=script,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        return "error", [f"[lean-axioms] #print axioms failed (rc={proc.returncode}): {detail}"]

    errors: list[str] = []
    stdout_lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    for thm in theorems:
        expected = f"'OsintProofs.{thm}' does not depend on any axioms"
        if expected not in stdout_lines:
            matching = [ln for ln in stdout_lines if f"OsintProofs.{thm}" in ln]
            observed = matching[0] if matching else "<missing output>"
            errors.append(
                f"[lean-axioms] Theorem OsintProofs.{thm} is not axiom-free: {observed}"
            )
    return f"{len(theorems)}/{len(theorems)} axiom-free", errors


def check_lean_hygiene_and_drift(*, require_lean_axioms: bool = False) -> tuple[str, list[str]]:
    errors: list[str] = []
    lean_files = sorted(LEAN_DIR.rglob("*.lean"))
    lean_files = [p for p in lean_files if ".lake" not in p.parts]
    if not lean_files:
        return "0", ["[lean] No .lean files found in formal/lean/"]

    for path in lean_files:
        stripped = _strip_lean_comments(path.read_text(encoding="utf-8"))
        for lineno, line in enumerate(stripped.splitlines(), start=1):
            match = FORBIDDEN_LEAN_KEYWORDS.search(line)
            if match:
                rel_lean = path.relative_to(REPO_ROOT)
                errors.append(
                    f"[lean] Forbidden keyword '{match.group(1)}' in {rel_lean}:{lineno}"
                )

    drift = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "export_lean_tables.py"), "--check"],
        capture_output=True,
        text=True,
    )
    if drift.returncode != 0:
        errors.append(f"[lean-drift] {drift.stderr.strip() or drift.stdout.strip()}")

    axiom_status, axiom_errors = _check_lean_axioms(require_lean_axioms)
    errors.extend(axiom_errors)

    return axiom_status, errors


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify UK OSINT Nexus architecture ratchets.")
    parser.add_argument(
        "--require-lean-axioms",
        action="store_true",
        help="Fail if 'lake' is unavailable to run the dynamic #print axioms check.",
    )
    args = parser.parse_args(argv)

    all_errors: list[str] = []
    all_errors.extend(check_layer_boundaries())
    all_errors.extend(check_adapter_hygiene())
    any_count, any_errors = check_any_baseline()
    all_errors.extend(any_errors)
    all_errors.extend(check_tla_models_sync())
    axiom_status, lean_errors = check_lean_hygiene_and_drift(
        require_lean_axioms=args.require_lean_axioms
    )
    all_errors.extend(lean_errors)

    if all_errors:
        print("ARCHITECTURE RATCHET VIOLATIONS:", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        "Architecture ratchets PASSED "
        f"(Any={any_count}/{MAX_ANY_OCCURRENCES}, layer DAG clean, "
        "0 ad-hoc AsyncClient, 0 stderr swallowing, TLA Models synced, "
        f"Lean drift=0, 0 forbidden keywords, axioms={axiom_status})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
