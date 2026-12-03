"""Render a `PrImpact` as a markdown PR comment."""

from __future__ import annotations

import re

from .pr_diff_analyzer import ColumnChange, PrImpact

_RISK_ICON = {"high": "🔴 high", "medium": "🟠 medium", "low": "🟢 low", "info": "⚪ info"}
MAX_LISTED = 10


def risk(change: ColumnChange) -> str:
    if change.kind == "added":
        return "info"
    if change.impact is None:
        return "medium"  # unknown to the graph: cannot prove it is safe
    if change.impact["exposures"]:
        return "high"
    return "medium" if change.impact["downstream"] else "low"


def _code(text) -> str:
    """Inline code span for names that come from the (untrusted) diff: no backticks can break out."""
    return "`" + str(text).replace("`", "'").replace("\n", " ") + "`"


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>~])")


def _md(text) -> str:
    """Escape markdown in free text that may carry diff-controlled names (no links/images/HTML)."""
    return _MD_SPECIAL.sub(r"\\\1", str(text)).replace("\n", " ")


def _listed(items: list[str]) -> str:
    shown = ", ".join(_code(i) for i in items[:MAX_LISTED])
    return shown + (f" … (+{len(items) - MAX_LISTED})" if len(items) > MAX_LISTED else "")


def _change_section(c: ColumnChange) -> list[str]:
    title = {"renamed": f"{_code(c.id)} renamed → {_code(c.new_column)}", "dropped": f"{_code(c.id)} dropped",
             "changed": f"{_code(c.id)} logic changed", "added": f"{_code(c.id)} added",
             "model_renamed": f"model {_code(c.model)} renamed → {_code(c.new_column)}"}[c.kind]
    lines = [f"### {title} — risk {_RISK_ICON[risk(c)]}", f"- Lineage: {_md(c.detail)}"]
    if c.impact:
        imp = c.impact
        lines.append(f"- Downstream: {imp['summary']}")
        if imp["downstream"]:
            lines.append(f"- Columns that read it: {_listed([d['id'] for d in imp['downstream']])}")
        for e in imp["exposures"]:
            via = " (via its table only)" if e.get("via_start_table_only") else ""
            lines.append(f"- 📊 Breaks **{e['label'] or e['id']}** ({e['type']}) through {_listed(e['via_tables'])}{via}")
        if imp["tests_on_impacted_columns"]:
            tests = [t for row in imp["tests_on_impacted_columns"] for t in row["tests"]]
            lines.append(f"- Tests to re-run: {_listed(sorted(set(tests)))}")
        if c.kind == "renamed":
            lines.append(f"- Fix: update readers to {_code(c.new_column)}, or keep {_code(c.column)} as an alias "
                         "for one release")
        if c.kind == "model_renamed":
            lines.append(f"- Fix: update every `ref('{c.model}')`, or set `alias`/keep a view named {_code(c.model)}")
    return lines


def render_markdown(result: PrImpact) -> str:
    breaking = [c for c in result.changes if c.kind != "added"]
    out = ["## Lineage Copilot — PR impact", ""]
    if not result.changes and result.skipped:
        out.append(f"⚠️ Could not analyse {len(result.skipped)} file(s) — see below. Impact unknown.")
    elif not result.changes:
        out.append("No output-column changes detected in dbt models.")
    else:
        worst = max((risk(c) for c in breaking), key=["info", "low", "medium", "high"].index, default="info")
        out.append(f"**{len(breaking)} breaking column change(s)**, overall risk {_RISK_ICON[worst]}.")
        out.append("")
        for c in sorted(result.changes, key=lambda c: (c.kind == "added", c.id)):
            out += _change_section(c) + [""]
        owners: dict[str, list[str]] = {}
        for c in breaking:
            for n in c.notify:
                owners.setdefault(n["owner"], []).extend(n["reasons"])
        if owners:
            out.append("### Who to notify")
            out += [f"- **{o}** — {'; '.join(dict.fromkeys(r))}" for o, r in sorted(owners.items())]
            out.append("")
    if result.skipped:
        out.append("### Not analysed")
        out += [f"- {_md(s)}" for s in result.skipped]
    out.append("\n_Every claim above is a path in the Relate lineage graph (`impact` / `who_to_notify`)._")
    return "\n".join(out).rstrip() + "\n"
