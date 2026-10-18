"""Self-contained HTML dashboard: no scripts, no external assets, charts are inline SVG."""
from __future__ import annotations

from html import escape
from typing import Any

from dataforge.checks.base import FAMILIES
from dataforge.issues import response_stats
from dataforge.report.svg import hbar_chart, line_chart
from dataforge.scoring import (
    coverage, health_series, metric_health, reliability, tables_monitored_series,
)
from dataforge.store import Store

LABELS = {
    "pipeline_reliability": "Pipeline reliability", "uniqueness": "Uniqueness",
    "completeness": "Completeness", "distribution": "Distributions",
    "validity": "Validity", "custom": "Custom",
}
CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1c2430;--muted:#667085;--line:#e4e7ec;--bar:#475467;--track:#eaecf0;
--good:#2e9e5b;--warn:#e2b93b;--bad:#d64545;--c1:#1d4ed8;--c2:#ca8a04;--c3:#8b5cf6;--c4:#0891b2;--c5:#1f2937;--c6:#9ca3af}
@media (prefers-color-scheme:dark){:root{--bg:#10141b;--card:#171c25;--ink:#e6e9ef;--muted:#98a2b3;--line:#2a3140;
--bar:#98a2b3;--track:#2a3140;--c1:#60a5fa;--c2:#facc15;--c3:#a78bfa;--c4:#22d3ee;--c5:#e5e7eb;--c6:#9ca3af}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px}header{display:flex;justify-content:space-between;align-items:baseline}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 12px}h3{font-size:12px;color:var(--muted);margin:0 0 6px;font-weight:600}
.muted{fill:var(--muted);color:var(--muted)}.grid-2{display:grid;grid-template-columns:2fr 1fr;gap:16px;margin-bottom:16px}
.grid-3{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:16px}
.inner{display:grid;grid-template-columns:1fr 1fr;gap:16px}.kpi{font-size:28px;font-weight:650}.kpi small{font-size:13px;color:var(--muted);font-weight:400}
svg{width:100%;height:auto;display:block}.grid{stroke:var(--line);stroke-width:1}.tick,.label{font-size:10px;fill:var(--muted)}
.label{fill:var(--ink)}.track{fill:var(--track)}.bar{fill:var(--bar)}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}th{font-size:12px;color:var(--muted)}td.n,th.n{text-align:right}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}.pill{display:inline-block;width:6px;height:16px;border-radius:3px;margin-right:6px;vertical-align:middle}
@media (max-width:760px){.grid-2,.grid-3,.inner{grid-template-columns:1fr}}
"""


def _tone(ratio: float | None) -> str:
    if ratio is None:
        return "var(--track)"
    return "var(--good)" if ratio >= 0.8 else "var(--warn)" if ratio >= 0.5 else "var(--bad)"


def _pct(ratio: float | None) -> str:
    return "n/a" if ratio is None else f"{ratio * 100:.0f}%"


def render_dashboard(store: Store, updated: str) -> str:
    cov, rel = coverage(store), reliability(store)
    health, series = metric_health(store), health_series(store)
    resp = response_stats(store)
    tables = tables_monitored_series(store)
    cov_items = [(LABELS[f], cov["by_family"][f]) for f in FAMILIES]
    legend_series = {LABELS[f]: series[f] for f in FAMILIES if series[f]}
    rows = "".join(
        f'<tr><td><span class="dot" style="background:var(--c{i + 1})"></span>{escape(LABELS[h["family"]])}</td>'
        f'<td class="n">{h["metrics"]}</td><td class="n">{h["issues"]}</td>'
        f'<td class="n"><span class="pill" style="background:{_tone(h["pct_healthy"])}"></span>{_pct(h["pct_healthy"])}</td></tr>'
        for i, h in enumerate(health))
    closed = sorted(resp["closed_by_user"].items(), key=lambda kv: (-kv[1], kv[0]))
    resolve = resp["avg_hours_to_resolve"]
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DataForge dashboard</title><style>{CSS}</style></head><body><main>
<header><h1>DataForge · Data quality dashboard</h1><span class="muted">Updated: {escape(updated)}</span></header>
<div class="grid-2" style="margin-top:16px">
<section class="card"><h2>Monitoring coverage</h2><div class="inner">
<div><h3>Table monitoring</h3><div class="kpi">{cov['tables']} <small>tables currently monitored</small></div>
{line_chart({"Tables": [(d, float(n)) for d, n in tables]}, title="Tables monitored over time")}</div>
<div><h3>Table coverage</h3><div class="kpi">{_pct(cov['overall'])} <small>coverage score</small></div>
{hbar_chart(cov_items, percent=True, title="Coverage by check family")}</div></div></section>
<section class="card"><h2>Pipeline reliability</h2><h3>Table freshness</h3>
<div class="kpi" style="color:{_tone(rel['score'])}">{_pct(rel['score'])} <small>reliability score</small></div>
{line_chart({"Reliability": rel["series"]}, percent=True, title="Reliability over time")}</section></div>
<section class="card"><h2>Data quality</h2><div class="inner"><div><h3>Metric health</h3>
{line_chart(legend_series, percent=True, height=210, title="Metric health by family")}</div>
<div><table><thead><tr><th>Metric type</th><th class="n">Metrics</th><th class="n">Issues</th><th class="n">% healthy</th></tr></thead>
<tbody>{rows}</tbody></table></div></div></section>
<section class="card"><h2>Issue response</h2><div class="grid-3">
<div><h3>Issues closed by user</h3><div class="kpi">{resp['closed']} <small>issues closed</small></div>
{hbar_chart(closed, title="Issues closed by user")}</div>
<div><h3>Average time to resolution</h3><div class="kpi">{'n/a' if resolve is None else f'{resolve:.1f}'} <small>hours to resolve</small></div>
<p class="muted">{resp['open']} open · {resp['total']} total</p></div>
<div><h3>Issues interacted with</h3><div class="kpi">{_pct(resp['pct_interacted'])} <small>of issues have been interacted with</small></div></div>
</div></section></main></body></html>
"""


def dashboard_summary(store: Store) -> dict[str, Any]:
    """Machine-readable twin of the dashboard, handy for tests and scripting."""
    return {"coverage": coverage(store), "reliability": reliability(store),
            "health": metric_health(store), "issues": response_stats(store)}
