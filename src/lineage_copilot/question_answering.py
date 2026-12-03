"""`answer_question`: Claude agent first, deterministic offline plan as fallback.

Shared by the CLI (`ask`) and the Streamlit UI so both degrade the same way
when there are no credentials or the API errors out.

With a `GraphWorker` (UI), the agent loop — slow Claude HTTP calls — runs on
the caller's thread and only the tool calls hop onto the worker thread, so
other sessions' graph queries are never stuck behind a model request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from . import agent_loop
from .agent_loop import AgentResult, AgentStep
from .lineage_graph_access import LineageGraph
from .lineage_tools import call_tool
from .offline_answer import offline_answer

if TYPE_CHECKING:
    from .graph_worker import GraphWorker


def answer_question(question: str, graph: LineageGraph | None = None, offline: bool = False,
                    max_tool_calls: int = 8, on_step: Callable[[AgentStep], None] | None = None,
                    worker: "GraphWorker | None" = None) -> tuple[AgentResult, str | None]:
    """(result, note). `note` explains why the offline plan was used, if it was.

    Pass either `graph` (same thread, CLI) or `worker` (UI).
    """
    def offline_plan() -> AgentResult:
        return worker.run(lambda g: offline_answer(question, g)) if worker else offline_answer(question, graph)

    if offline:
        return offline_plan(), "offline mode requested"
    import anthropic  # lazy: offline use never needs the SDK

    run_tool = (lambda name, args: worker.run(call_tool, name, args)) if worker else None
    try:
        return agent_loop.run_agent(question, graph, max_tool_calls=max_tool_calls, on_step=on_step,
                                    run_tool=run_tool), None
    except anthropic.APIStatusError as exc:  # bad key, unknown model, rate limit, overload...
        note = f"Claude API error {exc.status_code} ({type(exc).__name__}) — answered offline"
    except (anthropic.APIConnectionError, anthropic.APITimeoutError):
        note = "cannot reach the Claude API (connection error or timeout) — answered offline"
    except TypeError as exc:  # the SDK raises TypeError when no credentials are configured at all
        if "authentication" not in str(exc).lower():
            raise
        note = "no ANTHROPIC_API_KEY / `ant auth login` profile — answered offline"
    return offline_plan(), note
