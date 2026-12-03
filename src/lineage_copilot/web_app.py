"""Web UI — `lineage-copilot ui`: a FastAPI JSON API plus a static single-page app.

The page (``web/``) is plain HTML/CSS/JS, no build step. Every endpoint is a
thin wrapper over the same lineage tools the CLI, agent and MCP server use, so
the UI shows exactly the paths (and the Cypher) the Relate store returned.

Relate connections are thread-affine and FastAPI serves requests on a thread
pool, so one `GraphWorker` thread owns the read-only store and every graph call
is sent to it.
"""

from __future__ import annotations

import logging
import os
import threading
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent_loop import model_name
from .column_embedder import embed_texts
from .dbt_artifacts_loader import load_dbt_project
from .graph_worker import GraphWorker
from .lineage_tools import call_tool
from .pr_diff_analyzer import add_graph_impact, analyze_patch
from .pr_impact_report import render_markdown, risk
from .question_answering import answer_question

WEB_DIR = Path(__file__).with_name("web")
MAX_DIFF_CHARS = 200_000  # a dbt PR diff, not a repo dump
MAX_QUESTION_CHARS = 2_000
_RISK_ORDER = ["info", "low", "medium", "high"]
log = logging.getLogger(__name__)


class DiffIn(BaseModel):
    diff: str = Field(max_length=MAX_DIFF_CHARS)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    offline: bool = False


_SERVER_FAILURES = ("graph query failed", "internal error")


def _tool_or_404(worker: GraphWorker, name: str, args: dict) -> dict:
    """Run a lineage tool and map its error: unknown id → 404, dashboard passed to impact → 409
    (the page switches to root cause), store/tool failure → 500. The message is kept as detail."""
    res = worker.run(call_tool, name, args)
    err = res.get("error")
    if err is None:
        return res
    if err.startswith(_SERVER_FAILURES):
        status = 500
    elif not err.startswith("no column") and "lineage leaf" in err:
        status = 409
    else:
        status = 404
    raise HTTPException(status_code=status, detail=err)


def _serialize_pr(result) -> dict:
    """`PrImpact` → JSON: structured changes for the page plus the markdown PR comment."""
    changes = []
    for c in sorted(result.changes, key=lambda c: (c.kind == "added", c.id)):
        changes.append({"id": c.id, "kind": c.kind, "model": c.model, "column": c.column,
                        "new_column": c.new_column, "detail": c.detail, "risk": risk(c),
                        "impact": c.impact, "notify": c.notify})
    breaking = [c for c in changes if c["kind"] != "added"]
    overall = max((c["risk"] for c in breaking), key=_RISK_ORDER.index, default="info")
    return {"changes": changes, "breaking": len(breaking), "risk": overall,
            "skipped": result.skipped, "markdown": render_markdown(result)}


def create_app(store: str | Path, artifacts: str | Path, repo_root: str | Path = ".",
               examples_dir: str | Path = "examples", warm_embeddings: bool = True,
               allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")) -> FastAPI:
    store, artifacts, repo_root, examples_dir = Path(store), Path(artifacts), Path(repo_root), Path(examples_dir)
    worker = GraphWorker(store)
    if warm_embeddings:  # torch import takes ~15 s: start it now, off the graph thread so graph calls don't wait
        def warm() -> None:
            try:
                embed_texts(["warm-up"])
            except Exception as exc:  # noqa: BLE001 - fuzzy search just loads lazily later
                log.error("embedding warm-up failed: %s", exc)

        threading.Thread(target=warm, name="embed-warmup", daemon=True).start()

    app = FastAPI(title="Lineage Copilot", docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))  # blocks DNS rebinding
    app.state.worker = worker

    @lru_cache(maxsize=1)
    def project():
        return load_dbt_project(artifacts)

    @app.get("/api/meta")
    def meta() -> dict:
        rows = worker.run(lambda g: g.rows(
            "MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label"))
        edges = worker.run(lambda g: g.rows("MATCH ()-[r]->() RETURN count(r) AS n"))
        nodes = worker.run(lambda g: g.rows("MATCH (n) RETURN count(n) AS n"))  # labels overlap (Model is a Table)
        return {"store": str(store), "counts": {r["label"]: r["n"] for r in rows},
                "nodes": nodes[0]["n"] if nodes else 0,
                "relationships": edges[0]["n"] if edges else 0,
                "model": model_name(), "has_key": bool(os.environ.get("ANTHROPIC_API_KEY"))}

    @app.get("/api/resolve")
    def resolve(text: str, limit: int = 8) -> dict:
        res = worker.run(call_tool, "resolve", {"text": text[:200], "limit": max(1, min(limit, 20))})
        return {"result": res.get("result") or [], "hint": res.get("error") or res.get("hint")}

    @app.get("/api/impact")
    def impact(ref: str) -> dict:
        res = _tool_or_404(worker, "impact", {"ref": ref})
        notify = worker.run(call_tool, "who_to_notify", {"ref": ref})
        return {**res, "notify": (notify.get("result") or {}).get("notify", []),
                "cypher": res.get("cypher", []) + notify.get("cypher", [])}

    @app.get("/api/root-cause")
    def root_cause(ref: str) -> dict:
        return _tool_or_404(worker, "root_cause", {"ref": ref})

    @app.get("/api/examples")
    def examples() -> list[dict]:
        paths = sorted(examples_dir.glob("*.patch")) if examples_dir.is_dir() else []
        return [{"name": p.name, "diff": p.read_text(encoding="utf-8", errors="replace")} for p in paths]

    @app.post("/api/pr-impact")
    def pr_impact(body: DiffIn) -> dict:
        if not body.diff.strip():
            raise HTTPException(status_code=422, detail="Paste a unified diff first.")
        try:
            proj = project()
        except Exception as exc:  # noqa: BLE001 - missing dbt artifacts: say so, keep the other screens alive
            raise HTTPException(status_code=503, detail=f"dbt artifacts unavailable: {exc}") from exc
        try:
            result = worker.run(lambda g: add_graph_impact(analyze_patch(body.diff, proj, repo_root), g))
        except Exception as exc:  # noqa: BLE001 - PatchError or anything odd: a message, not a traceback
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        return _serialize_pr(result)

    @app.post("/api/ask")
    def ask(body: AskIn) -> dict:
        result, note = answer_question(body.question, offline=body.offline, worker=worker)
        steps = [{"tool": s.tool, "input": s.input, "error": s.result.get("error"),
                  "result": s.result.get("result") if s.tool in ("impact", "root_cause") else None,
                  "cypher": s.result.get("cypher", [])} for s in result.steps]
        return {"answer": result.answer, "steps": steps, "model": result.model, "note": note,
                "offline": result.model is None}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
