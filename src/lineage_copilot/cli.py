"""Command-line entry point: `lineage-copilot <command>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .relate_store import DEFAULT_STORE

DEFAULT_DBT_ARTIFACTS = Path("dbt/jaffle_shop/dbt-artifacts")


def _cmd_ingest(args: argparse.Namespace) -> int:
    from .graph_ingest import ingest  # lazy: pulls in sentence-transformers

    stats = ingest(Path(args.artifacts), Path(args.out))
    print(f"Wrote {args.out}")
    print("  nodes:", ", ".join(f"{k}={v}" for k, v in sorted(stats.nodes.items())))
    print("  relationships:", ", ".join(f"{k}={v}" for k, v in sorted(stats.relationships.items())))
    if stats.missing_documented_columns:
        print("  doc drift — documented but missing:", ", ".join(stats.missing_documented_columns))
    if stats.unresolved_columns:
        print("  lineage unresolved:", ", ".join(stats.unresolved_columns))
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import run_stdio

    run_stdio(Path(args.store))
    return 0


def _print_steps(steps) -> None:
    for i, step in enumerate(steps, 1):
        args = ", ".join(f"{k}={v!r}" for k, v in step.input.items())
        status = "error: " + step.result["error"] if "error" in step.result else "ok"
        print(f"  [{i}] {step.tool}({args}) → {status}", file=sys.stderr)


def _cmd_ask(args: argparse.Namespace) -> int:
    from .lineage_graph_access import LineageGraph
    from .question_answering import answer_question

    with LineageGraph(Path(args.store)) as graph:
        result, note = answer_question(args.question, graph, offline=args.offline,
                                       max_tool_calls=args.max_tool_calls,
                                       on_step=(lambda s: _print_steps([s])) if args.verbose else None)
    if note:
        print(f"note: {note}", file=sys.stderr)
        if args.verbose:
            _print_steps(result.steps)
    print(result.answer)
    if args.verbose:
        print(f"\n({len(result.steps)} tool calls, model {result.model or 'offline'})", file=sys.stderr)
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    import subprocess

    app = Path(__file__).with_name("ui_app.py")
    if not Path(args.store).is_file():
        raise FileNotFoundError(f"{args.store} not found — run `lineage-copilot ingest` first")
    # headless: no first-run email prompt on stdin, no telemetry; local-only address
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.headless", "true",
           "--server.address", "localhost", "--server.port", str(args.port),
           "--browser.gatherUsageStats", "false", "--",
           "--store", args.store, "--artifacts", args.artifacts, "--repo-root", args.repo_root]
    print(f"Lineage Copilot UI → http://localhost:{args.port}  (Ctrl+C to stop)", flush=True)
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 130


def _cmd_pr_impact(args: argparse.Namespace) -> int:
    from .dbt_artifacts_loader import load_dbt_project
    from .lineage_graph_access import LineageGraph
    from .pr_diff_analyzer import add_graph_impact, analyze_patch
    from .pr_impact_report import render_markdown

    from .pr_diff_parser import MAX_DIFF_BYTES

    stream = sys.stdin if args.diff == "-" else open(args.diff, encoding="utf-8", errors="replace")
    with stream:
        diff = stream.read(MAX_DIFF_BYTES + 1)  # bounded read; the parser rejects anything over the cap
    project = load_dbt_project(Path(args.artifacts))
    result = analyze_patch(diff, project, Path(args.repo_root))
    with LineageGraph(Path(args.store)) as graph:
        add_graph_impact(result, graph)
    report = render_markdown(result)
    if args.out:
        Path(args.out).write_text(report)
        print(f"Wrote {args.out}")
    else:
        print(report, end="")
    return 1 if result.skipped and not result.changes else 0  # nothing analysed: fail the CI step


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lineage-copilot", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="build the Relate lineage store from dbt artifacts")
    p_ingest.add_argument("--artifacts", default=str(DEFAULT_DBT_ARTIFACTS),
                          help="dbt target dir with manifest.json + catalog.json")
    p_ingest.add_argument("--out", default=str(DEFAULT_STORE), help="output .rl store file")
    p_ingest.set_defaults(func=_cmd_ingest)

    store_help = "lineage store (.rl) built by `ingest`"
    p_mcp = sub.add_parser("mcp", help="serve the lineage tools over MCP (stdio)")
    p_mcp.add_argument("--store", default=str(DEFAULT_STORE), help=store_help)
    p_mcp.set_defaults(func=_cmd_mcp)

    p_ask = sub.add_parser("ask", help="ask a lineage question (Claude agent; offline fallback without a key)")
    p_ask.add_argument("question")
    p_ask.add_argument("--store", default=str(DEFAULT_STORE), help=store_help)
    p_ask.add_argument("--offline", action="store_true", help="skip Claude; use the fixed offline plan")
    p_ask.add_argument("--max-tool-calls", type=int, default=8, choices=range(1, 21), metavar="N")
    p_ask.add_argument("-v", "--verbose", action="store_true", help="print each tool call to stderr")
    p_ask.set_defaults(func=_cmd_ask)

    p_pr = sub.add_parser("pr-impact", help="markdown impact report for a dbt PR diff")
    p_pr.add_argument("--diff", required=True, help="unified diff file (git diff), or - for stdin")
    p_pr.add_argument("--repo-root", default=".", help="checkout the diff paths are relative to")
    p_pr.add_argument("--artifacts", default=str(DEFAULT_DBT_ARTIFACTS),
                      help="dbt target dir with manifest.json + catalog.json")
    p_pr.add_argument("--store", default=str(DEFAULT_STORE), help=store_help)
    p_pr.add_argument("--out", help="write the report here instead of stdout")
    p_pr.set_defaults(func=_cmd_pr_impact)

    p_ui = sub.add_parser("ui", help="Streamlit UI on http://localhost:8501 (impact graph, PR diff, ask)")
    p_ui.add_argument("--store", default=str(DEFAULT_STORE), help=store_help)
    p_ui.add_argument("--artifacts", default=str(DEFAULT_DBT_ARTIFACTS),
                      help="dbt target dir with manifest.json + catalog.json")
    p_ui.add_argument("--repo-root", default=".", help="checkout that PR diff paths are relative to")
    p_ui.add_argument("--port", type=int, default=8501)
    p_ui.set_defaults(func=_cmd_ui)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, IsADirectoryError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - last resort: readable message, not a traceback
        print(f"error: unexpected {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
