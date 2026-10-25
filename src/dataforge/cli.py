"""Command-line interface (standard library ``argparse`` only)."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from dataforge import __version__
from dataforge.compare import compare_sources, summarize
from dataforge.config import ProjectConfig, load_project
from dataforge.engine import explain, iso, run_dataset
from dataforge.errors import ConfigError, DataForgeError, SchemaError
from dataforge.fsutil import atomic_write_text, read_text_strict
from dataforge.gen import GenSpec, write_project
from dataforge.issues import assign, comment, list_issues, resolve
from dataforge.notify import Notifier
from dataforge.pipeline import dry_run, load_pipeline, run_pipeline
from dataforge.profile import infer_schema, profile_source
from dataforge.report import export_json, export_metrics_csv, render_dashboard
from dataforge.schema import Schema, diff_schemas
from dataforge.scoring import known_metric_ids, metric_trend, run_history, sparkline
from dataforge.store import Store
from dataforge.watch import WatchEvent, watch


def _now(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ConfigError(f"--now: not an ISO timestamp: {value!r}") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _project(args: argparse.Namespace) -> ProjectConfig:
    return load_project(args.config)


def cmd_init(args: argparse.Namespace) -> int:
    cfg = write_project(args.directory, GenSpec(rows=args.rows, seed=args.seed))
    print(f"created demo project: {cfg}")
    print(f"next: dataforge run {cfg} && dataforge report {cfg}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    project = _project(args)
    for ds in project.datasets:
        from dataforge.engine import build_checks

        with Store() as scratch:
            build_checks(ds, scratch, datetime.now(timezone.utc))  # compiles every rule
        print(f"ok  {ds.name}: {len(ds.schema.fields)} fields, "
              f"{len(ds.schema.rules) + len(ds.rules)} rules, source {ds.path.name}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    project = _project(args)
    now = _now(args.now)
    targets = [project.dataset(args.dataset)] if args.dataset else list(project.datasets)
    worst = 0
    notifier = Notifier(project.notifications, cwd=project.base_dir)
    with Store(project.database) as store:
        for ds in targets:
            out = run_dataset(ds, store, now, project.output_dir, force=args.force, notifier=notifier)
            for problem in out.notification_errors:
                print(f"  warning: notification failed: {problem}", file=sys.stderr)
            if out.status == "skipped":
                print(f"{ds.name}: unchanged input, run {out.run_id} already recorded (use --force to rerun)")
                continue
            if out.status == "failed":
                print(f"{ds.name}: FAILED - {out.error}")
                worst = max(worst, 2)
                continue
            print(f"{ds.name}: {out.rows_total} rows, {out.rows_quarantined} quarantined, "
                  f"{len(out.metrics) - len(out.unhealthy)}/{len(out.metrics)} metrics healthy, "
                  f"issues +{out.issues.opened} / auto-resolved {out.issues.auto_resolved}")
            for line in explain(out):
                print(f"  - {line}")
            if out.unhealthy and args.fail_on_issues:
                worst = max(worst, 1)
    return worst


def cmd_report(args: argparse.Namespace) -> int:
    project = _project(args)
    with Store(project.database) as store:
        html = render_dashboard(store, iso(_now(args.now)).replace("T", " "))
    target = Path(args.out) if args.out else project.output_dir / "dashboard.html"
    atomic_write_text(target, html)
    print(f"wrote {target}")
    return 0


def cmd_issues(args: argparse.Namespace) -> int:
    project = _project(args)
    now = iso(_now(args.now))
    with Store(project.database) as store:
        if args.action == "list":
            for i in list_issues(store, status=args.status):
                who = i["assignee"] or "-"
                print(f"#{i['id']:<4} {i['status']:<8} {i['family']:<20} {who:<10} {i['title']}")
        elif args.action == "assign":
            assign(store, int(args.id), args.user)
            print(f"issue {args.id} assigned to {args.user}")
        elif args.action == "resolve":
            resolve(store, int(args.id), args.user, now)
            print(f"issue {args.id} resolved by {args.user}")
        else:
            comment(store, int(args.id))
            print(f"issue {args.id} acknowledged")
    return 0


def cmd_diff_schema(args: argparse.Namespace) -> int:
    old = Schema.from_json(read_text_strict(args.old, SchemaError, "schema file"))
    new = Schema.from_json(read_text_strict(args.new, SchemaError, "schema file"))
    changes = diff_schemas(old, new)
    for c in changes:
        print(c)
    if not changes:
        print("schemas are identical")
    return 1 if any(c.breaking for c in changes) else 0


def cmd_transform(args: argparse.Namespace) -> int:
    pipeline = load_pipeline(args.pipeline)
    if args.dry_run:
        res = dry_run(pipeline, args.input, sample=args.sample)
        print(f"dry run on first {res.rows_in} rows: {res.rows_out} would be written")
        for s in res.steps:
            print(f"  {s.name:<10} in={s.rows_in:<7} out={s.rows_out:<7} errors={s.errors}")
        for row in res.preview:
            print("  " + json.dumps(row, sort_keys=True, default=str))
        return 0
    if not args.output:
        raise ConfigError("--output is required unless --dry-run is given")
    res = run_pipeline(pipeline, args.input, args.output, chunk_size=args.chunk_size)
    note = f" (resumed after {res.resumed_from} records)" if res.resumed_from else ""
    print(f"{res.status}: {res.rows_in} in, {res.rows_out} out, {res.rows_quarantined} quarantined{note}")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    prof = profile_source(args.input, args.format, args.delimiter, args.sample)
    if args.json:
        print(json.dumps(prof.to_dict(), indent=2, sort_keys=True))
        return 0
    print(f"{prof.rows} rows, {prof.quarantined} quarantined, {len(prof.columns)} columns")
    print(f"{'column':<20}{'type':<10}{'nulls':>8}{'distinct':>10}  summary")
    for c in prof.columns:
        if c.mean is not None:
            summary = f"min={c.minimum:g} max={c.maximum:g} mean={c.mean:.4g} sd={c.stdev:.4g}"
        else:
            top = ", ".join(f"{v}({n})" for v, n in c.top_values[:3])
            summary = f"len {c.min_length}-{c.max_length}; top: {top}"
        capped = "+" if c.distinct_capped else ""
        print(f"{c.name:<20}{c.inferred_type:<10}{c.null_rate:>8.1%}{c.distinct:>9}{capped:<1} {summary}")
    return 0


def cmd_infer_schema(args: argparse.Namespace) -> int:
    prof = profile_source(args.input, args.format, args.delimiter, args.sample)
    schema, renamed = infer_schema(prof, args.name, bounds=args.bounds, min_share=1.0 if args.strict_types else 0.97)
    text = schema.to_json() + "\n"
    if args.out:
        atomic_write_text(args.out, text)
        print(f"wrote {args.out} ({len(schema.fields)} fields)")
    else:
        print(text, end="")
    for new, old in renamed.items():
        print(f"note: column {old!r} was renamed to {new!r}; map it before running checks", file=sys.stderr)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    res = compare_sources(args.old, args.new, args.key, ignore=args.ignore, sample=args.sample)
    if args.json:
        print(json.dumps(res.to_dict(), indent=2, sort_keys=True))
    else:
        for line in summarize(res):
            print(line)
    return 0 if res.identical else 1


def cmd_history(args: argparse.Namespace) -> int:
    project = _project(args)
    with Store(project.database) as store:
        if args.metric:
            matches = [m for m in known_metric_ids(store, args.dataset) if args.metric in m]
            if not matches:
                raise ConfigError(f"no metric id contains {args.metric!r}")
            for mid in matches:
                trend = metric_trend(store, mid)
                values = [t["value"] for t in trend]
                healthy = sum(t["healthy"] for t in trend)
                print(f"{mid}  {sparkline(values)}  ({healthy}/{len(trend)} runs healthy)")
            return 0
        rows = run_history(store, args.dataset, args.limit)
        print(f"{'started':<20}{'dataset':<14}{'status':<9}{'rows':>8}{'quar.':>7}{'healthy':>10}  run")
        for r in rows:
            health = f"{r['healthy']}/{r['metrics']}" if r["metrics"] else "-"
            print(f"{r['started_at']:<20}{r['dataset']:<14}{r['status']:<9}{r['rows_total']:>8}"
                  f"{r['rows_quarantined']:>7}{health:>10}  {r['run_id']}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    project = _project(args)
    with Store(project.database) as store:
        text = export_json(store) if args.format == "json" else export_metrics_csv(store)
    if args.out:
        atomic_write_text(args.out, text)
        print(f"wrote {args.out}")
    else:
        print(text, end="")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    project = _project(args)

    def show(event: WatchEvent) -> None:
        o = event.outcome
        if o.status == "failed":
            print(f"[{event.cycle}] {event.dataset}: FAILED - {o.error}", flush=True)
        elif o.status == "skipped":
            print(f"[{event.cycle}] {event.dataset}: file touched, content unchanged", flush=True)
        else:
            print(f"[{event.cycle}] {event.dataset}: {o.rows_total} rows, {len(o.unhealthy)} unhealthy metrics, "
                  f"issues +{o.issues.opened}/auto-resolved {o.issues.auto_resolved}", flush=True)
            for line in explain(o):
                print(f"    - {line}", flush=True)

    print(f"watching {len(project.datasets)} dataset(s) every {args.interval:g}s (Ctrl-C to stop)", flush=True)
    try:
        with Store(project.database) as store:
            watch(project, store, args.interval, args.cycles, on_event=show)
    except KeyboardInterrupt:
        print("stopped")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dataforge", description="Local-first data quality platform.")
    p.add_argument("--version", action="version", version=f"dataforge {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a demo project with synthetic data")
    s.add_argument("directory")
    s.add_argument("--rows", type=int, default=1000)
    s.add_argument("--seed", type=int, default=42)
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("validate", help="check a project config, schemas and rules")
    s.add_argument("config")
    s.set_defaults(func=cmd_validate)

    s = sub.add_parser("run", help="run quality checks")
    s.add_argument("config")
    s.add_argument("--dataset")
    s.add_argument("--force", action="store_true", help="record a new run even if the input is unchanged")
    s.add_argument("--fail-on-issues", action="store_true", help="exit 1 when any metric is unhealthy")
    s.add_argument("--now", help="ISO timestamp to use as the run time (default: current UTC)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("history", help="list past runs, or trend a metric across runs")
    s.add_argument("config")
    s.add_argument("--dataset")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--metric", help="substring of a metric id, e.g. completeness:shipped_at")
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("export", help="export dashboard numbers as JSON or latest metrics as CSV")
    s.add_argument("config")
    s.add_argument("--format", choices=["json", "csv"], default="json")
    s.add_argument("--out")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("watch", help="rerun checks whenever a source file changes")
    s.add_argument("config")
    s.add_argument("--interval", type=float, default=5.0)
    s.add_argument("--cycles", type=int, help="stop after N polls (default: run until interrupted)")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("report", help="render the HTML dashboard")
    s.add_argument("config")
    s.add_argument("--out")
    s.add_argument("--now")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("issues", help="list and manage issues")
    s.add_argument("config")
    s.add_argument("action", choices=["list", "assign", "resolve", "comment"])
    s.add_argument("id", nargs="?")
    s.add_argument("user", nargs="?")
    s.add_argument("--status", choices=["open", "resolved"])
    s.add_argument("--now")
    s.set_defaults(func=cmd_issues)

    s = sub.add_parser("diff-schema", help="compare two schema files (exit 1 if breaking)")
    s.add_argument("old")
    s.add_argument("new")
    s.set_defaults(func=cmd_diff_schema)

    for name, fn, help_ in (("profile", cmd_profile, "profile every column of a dataset"),
                            ("infer-schema", cmd_infer_schema, "draft a schema from a dataset")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("input")
        s.add_argument("--format", choices=["csv", "json", "jsonl"])
        s.add_argument("--delimiter")
        s.add_argument("--sample", type=int, help="only read the first N rows")
        if name == "profile":
            s.add_argument("--json", action="store_true")
        else:
            s.add_argument("--name", default="dataset")
            s.add_argument("--out")
            s.add_argument("--strict-types", action="store_true",
                           help="widen a column's type on any stray value (default tolerates up to 3%%)")
            s.add_argument("--bounds", action="store_true", help="also record observed min/max/max_length")
        s.set_defaults(func=fn)

    s = sub.add_parser("compare", help="diff two datasets by key (exit 1 if they differ)")
    s.add_argument("old")
    s.add_argument("new")
    s.add_argument("--key", nargs="+", required=True, help="one or more key columns")
    s.add_argument("--ignore", nargs="*", default=[], help="columns to leave out of the comparison")
    s.add_argument("--sample", type=int, default=25)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_compare)

    s = sub.add_parser("transform", help="apply a transformation pipeline")
    s.add_argument("--input", required=True)
    s.add_argument("--pipeline", required=True)
    s.add_argument("--output")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--sample", type=int, default=1000)
    s.add_argument("--chunk-size", type=int, default=5000)
    s.set_defaults(func=cmd_transform)
    return p


def _tolerate_console_encoding() -> None:
    """Legacy Windows consoles (cp1252) cannot print sparklines or arrows; substitute, never crash."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: Sequence[str] | None = None) -> int:
    _tolerate_console_encoding()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "issues" and args.action != "list" and (args.id is None or (
                args.action in ("assign", "resolve") and args.user is None)):
            parser.error(f"issues {args.action} needs an id" + (" and a user" if args.action != "comment" else ""))
        return int(args.func(args))
    except DataForgeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:  # must precede the generic OSError handler below
        # The reader (e.g. ``| head``) closed early. Point stdout at devnull so interpreter
        # shutdown does not raise a second error while flushing.
        import os

        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except OSError as exc:  # safety net: a clean message instead of a traceback
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
