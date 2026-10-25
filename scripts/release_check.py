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
FULL: dict[str, str] = {}  # complete tool output per check, written to release_check_report.txt
REPORT_PATH = ROOT / "release_check_report.txt"


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONUTF8": "1"}  # keep SYSTEMROOT etc. on Windows
    return subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                          capture_output=True, env=env)


def have_module(name: str) -> bool:
    return run([sys.executable, "-c", f"import {name}"]).returncode == 0


def check_tests() -> Result:
    p = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."])
    out = p.stdout + p.stderr
    FULL["tests"] = out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    summary = next((ln for ln in reversed(lines) if ln.startswith(("OK", "FAILED"))), "(no summary)")
    ran = next((ln for ln in lines if ln.startswith("Ran ")), "")
    failing = [ln.split(" (")[0] for ln in lines if ln.startswith(("FAIL:", "ERROR:"))]
    detail = f"{ran} - {summary}" + (f" | failing: {', '.join(failing[:5])}" if failing else "")
    return (PASS if p.returncode == 0 else FAIL, detail)


def check_ruff() -> Result:
    if not have_module("ruff") and not shutil.which("ruff"):
        return SKIP, "ruff is not installed (pip install -e '.[dev]')"
    cmd = ["ruff"] if shutil.which("ruff") else [sys.executable, "-m", "ruff"]
    p = run([*cmd, "check", "src", "tests", "--output-format", "concise"])
    out = (p.stdout + p.stderr).strip()
    FULL["ruff"] = out
    found = next((ln for ln in reversed(out.splitlines()) if ln.startswith(("Found", "All checks"))), "clean")
    return (PASS if p.returncode == 0 else FAIL, found)


def check_mypy() -> Result:
    if not have_module("mypy"):
        return SKIP, "mypy is not installed (pip install -e '.[dev]')"
    p = run([sys.executable, "-m", "mypy", "src"])
    out = (p.stdout + p.stderr).strip()
    FULL["mypy"] = out
    last = out.splitlines()[-1] if out else "clean"
    return (PASS if p.returncode == 0 else FAIL, last)


def check_coverage() -> Result:
    if not have_module("coverage"):
        return SKIP, "coverage is not installed (pip install -e '.[dev]')"
    a = run([sys.executable, "-m", "coverage", "run", "-m", "unittest", "discover", "-s", "tests", "-t", "."])
    if a.returncode != 0:
        FULL["coverage"] = a.stdout + a.stderr
        return FAIL, "tests failed under coverage (see the tests entry for which ones)"
    b = run([sys.executable, "-m", "coverage", "report", "--fail-under=85", "--include=src/*"])
    FULL["coverage"] = b.stdout + b.stderr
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
        # Build from a copy so the check never leaves build/ or *.egg-info folders in the working tree.
        project = Path(tmp) / "project"
        project.mkdir()
        shutil.copytree(SRC, project / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            if (ROOT / name).exists():
                shutil.copy(ROOT / name, project / name)
        offline_ok = have_module("setuptools")  # --no-build-isolation needs it; otherwise let pip fetch it
        cmd = [sys.executable, "-m", "pip", "install", "--no-deps", "--quiet", "--target", str(target), str(project)]
        if offline_ok:
            cmd.insert(5, "--no-build-isolation")
        p = run(cmd)
        if p.returncode != 0:
            FULL["package"] = p.stdout + p.stderr
            tail = (p.stderr or p.stdout).strip().splitlines()[-2:]
            text = (p.stderr + p.stdout).lower()
            no_network = any(w in text for w in ("connection", "network", "no matching distribution"))
            return (SKIP if no_network else FAIL), " | ".join(tail)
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
                FULL["smoke"] = f"dataforge {' '.join(args)}\n{p.stdout}\n{p.stderr}"
                return FAIL, f"`dataforge {args[0]}` exited {p.returncode}: {p.stderr.strip()[-200:]}"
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


def write_report(results: dict[str, Result]) -> None:
    """One file with everything needed to diagnose failures remotely: paste its contents."""
    import platform

    lines = [f"python {platform.python_version()} on {platform.platform()}", ""]
    lines += [f"{status:<5} {name:<9} {detail}" for name, (status, detail) in results.items()]
    for name, (status, _) in results.items():
        if status != PASS and FULL.get(name):
            lines += ["", f"===== {name} ({status}) =====", FULL[name].rstrip()]
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if any(st != PASS for st, _ in results.values()):
        print(f"\nFull details for every non-passing check: {REPORT_PATH}")
        print("Paste that file's contents (PowerShell: Get-Content release_check_report.txt).")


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
    write_report(results)
    print(f"\n{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped")
    if counts[SKIP]:
        print("Skipped checks did NOT run: install the dev extras and rerun before releasing.")
    return 1 if counts[FAIL] or (args.strict and counts[SKIP]) else 0


if __name__ == "__main__":
    sys.exit(main())
