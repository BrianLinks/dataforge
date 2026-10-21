#!/usr/bin/env python3
"""One-command release gate. Runs every check it can and says exactly what it could not run.

    python scripts/release_check.py            # run everything; SKIP never counts as PASS
    python scripts/release_check.py --strict   # a SKIP (missing tool) is also a failure
    python scripts/release_check.py --only tests version

Exit status: 0 if nothing failed (and, with --strict, nothing was skipped), otherwise 1.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
Result = tuple[str, str]  # (status, detail)


def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONUTF8": "1"}  # keep SYSTEMROOT etc. on Windows
    return subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                          capture_output=True, env=env, **kw)  # type: ignore[call-overload]


def have_module(name: str) -> bool:
    return run([sys.executable, "-c", f"import {name}"]).returncode == 0


def check_tests() -> Result:
    p = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."])
    tail = (p.stderr.strip().splitlines() or ["(no output)"])[-3:]
    return (PASS if p.returncode == 0 else FAIL, " | ".join(tail))


def check_ruff() -> Result:
    if not have_module("ruff") and not shutil.which("ruff"):
        return SKIP, "ruff is not installed (pip install -e '.[dev]')"
    cmd = ["ruff"] if shutil.which("ruff") else [sys.executable, "-m", "ruff"]
    p = run([*cmd, "check", "src", "tests"])
    return (PASS if p.returncode == 0 else FAIL, (p.stdout + p.stderr).strip()[-400:] or "clean")


def check_mypy() -> Result:
    if not have_module("mypy"):
        return SKIP, "mypy is not installed (pip install -e '.[dev]')"
    p = run([sys.executable, "-m", "mypy", "src"])
    return (PASS if p.returncode == 0 else FAIL, (p.stdout + p.stderr).strip()[-400:])


def check_coverage() -> Result:
    if not have_module("coverage"):
        return SKIP, "coverage is not installed (pip install -e '.[dev]')"
    a = run([sys.executable, "-m", "coverage", "run", "-m", "unittest", "discover", "-s", "tests", "-t", "."])
    if a.returncode != 0:
        return FAIL, "tests failed under coverage"
    b = run([sys.executable, "-m", "coverage", "report", "--fail-under=85", "--include=src/*"])
    last = (b.stdout.strip().splitlines() or ["?"])[-1]
    return (PASS if b.returncode == 0 else FAIL, last)


def check_version() -> Result:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    declared = re.search(r'^version = "([^"]+)"', pyproject, re.M)
    init = re.search(r'__version__ = "([^"]+)"', (SRC / "dataforge" / "__init__.py").read_text(encoding="utf-8"))
    if not declared or not init:
        return FAIL, "could not read a version from pyproject.toml or __init__.py"
    if declared.group(1) != init.group(1):
        return FAIL, f"pyproject says {declared.group(1)}, package says {init.group(1)}"
    if f"[{declared.group(1)}]" not in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"):
        return FAIL, f"CHANGELOG.md has no [{declared.group(1)}] section"
    return PASS, f"version {declared.group(1)} consistent across pyproject, package and changelog"


def check_package() -> Result:
    if shutil.which("pip") is None and not have_module("pip"):
        return SKIP, "pip is not available"
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "site"
        p = run([sys.executable, "-m", "pip", "install", "--no-build-isolation", "--no-deps",
                 "--quiet", "--target", str(target), "."])
        if p.returncode != 0:
            tail = (p.stderr or p.stdout).strip().splitlines()[-2:]
            return (SKIP if "setuptools" in " ".join(tail).lower() else FAIL), " | ".join(tail)
        built = {str(f.relative_to(target)) for f in (target / "dataforge").rglob("*.py")}
        expected = {str(f.relative_to(SRC)) for f in (SRC / "dataforge").rglob("*.py")}
        if built != expected:
            return FAIL, f"missing from the built package: {sorted(expected - built)[:5]}"
        if not (target / "dataforge" / "py.typed").exists():
            return FAIL, "py.typed missing from the built package"
        out = subprocess.run([sys.executable, "-m", "dataforge", "--version"], cwd=tmp, text=True,
                             capture_output=True, env={**os.environ, "PYTHONPATH": str(target)})
        if out.returncode != 0:
            return FAIL, f"installed package does not start: {out.stderr.strip()[-200:]}"
        return PASS, f"{len(built)} modules packaged; installed copy reports {out.stdout.strip()}"


def check_smoke() -> Result:
    with tempfile.TemporaryDirectory() as tmp:
        demo = Path(tmp) / "demo"
        steps = [
            ["init", str(demo), "--rows", "200"],
            ["validate", str(demo / "dataforge.json")],
            ["run", str(demo / "dataforge.json"), "--now", "2026-10-17T09:00:00"],
            ["report", str(demo / "dataforge.json"), "--now", "2026-10-17T09:00:00"],
            ["export", str(demo / "dataforge.json"), "--format", "csv"],
            ["history", str(demo / "dataforge.json")],
            ["profile", str(demo / "data" / "orders.csv")],
        ]
        for args in steps:
            p = run([sys.executable, "-m", "dataforge", *args])
            if p.returncode != 0:
                return FAIL, f"`dataforge {' '.join(a for a in args[:1])}` exited {p.returncode}: {p.stderr.strip()[-200:]}"
        dash = (demo / "out" / "dashboard.html").read_text(encoding="utf-8")
        if "<script" in dash or re.search(r"(?:src|href)=[\"']https?:", dash):
            return FAIL, "dashboard is not self-contained"
        return PASS, f"{len(steps)} README commands ran; dashboard is self-contained"


def check_links() -> Result:
    broken = []
    for doc in [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]:
        for target in re.findall(r"\]\(([^)#\s]+)\)", doc.read_text(encoding="utf-8")):
            if "://" in target or target.startswith("mailto:"):
                continue
            if not (doc.parent / target).exists():
                broken.append(f"{doc.name} -> {target}")
    return (FAIL, f"broken relative links: {broken}") if broken else (PASS, "no broken relative links")


CHECKS: dict[str, Callable[[], Result]] = {
    "tests": check_tests, "ruff": check_ruff, "mypy": check_mypy, "coverage": check_coverage,
    "version": check_version, "package": check_package, "smoke": check_smoke, "links": check_links,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--strict", action="store_true", help="treat SKIP as failure")
    parser.add_argument("--only", nargs="+", choices=list(CHECKS), help="run only these checks")
    args = parser.parse_args(argv)
    results: dict[str, Result] = {}
    for name in args.only or CHECKS:
        print(f"... {name}", end="\r", flush=True)
        results[name] = CHECKS[name]()
        status, detail = results[name]
        print(f"{status:<5} {name:<9} {detail}")
    counts = {s: sum(1 for st, _ in results.values() if st == s) for s in (PASS, FAIL, SKIP)}
    print(f"\n{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped")
    if counts[SKIP]:
        print("Skipped checks did NOT run: install the dev extras and rerun before releasing.")
    return 1 if counts[FAIL] or (args.strict and counts[SKIP]) else 0


if __name__ == "__main__":
    sys.exit(main())
