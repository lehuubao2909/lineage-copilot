"""Claude tool-use loop over the lineage tools (`lineage-copilot ask`).

A manual Messages-API loop (not the beta tool runner) because we need a hard
tool-call budget, a final no-tools turn when the budget runs out, and a
recorded trace of every tool call for the CLI/UI.

Credentials come from the environment (ANTHROPIC_API_KEY, or an
`ant auth login` profile). The model defaults to Claude Opus 5.5 and can be
overridden with LINEAGE_COPILOT_MODEL.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from .agent_system_prompt import SYSTEM_PROMPT
from .lineage_graph_access import LineageGraph
from .lineage_tools import TOOLS, call_tool

DEFAULT_MODEL = "claude-opus-5-5"
MAX_TOOL_CALLS = 8
MAX_TOKENS = 16000
API_TIMEOUT_S = 120.0  # per request; the SDK default (10 min) would freeze the UI far too long
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# models that accept server-side refusal fallbacks (`fallbacks: "default"`)
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}
BUDGET_EXHAUSTED = "tool budget exhausted — answer now with what you already have"


@dataclass
class AgentStep:
    tool: str
    input: dict
    result: dict  # full tool result, including the Cypher it ran


@dataclass
class AgentResult:
    answer: str
    steps: list[AgentStep] = field(default_factory=list)
    stop_reason: str | None = None
    model: str | None = None


def model_name() -> str:
    return os.environ.get("LINEAGE_COPILOT_MODEL", "").strip() or DEFAULT_MODEL


def tool_specs() -> list[dict]:
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema()} for t in TOOLS.values()]


def _for_model(result: dict) -> str:
    """Tool result as sent to Claude: drop the Cypher (kept for the UI trace) to save tokens."""
    return json.dumps({k: v for k, v in result.items() if k != "cypher"}, default=str, ensure_ascii=False)


def _text(content: list) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()


def _request(client: Any, model: str, messages: list, tools_allowed: bool):
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "tools": tool_specs(),
        "tool_choice": {"type": "auto" if tools_allowed else "none"},
        "messages": messages,
        "cache_control": {"type": "ephemeral"},  # tools + system + growing history are re-sent every turn
        "output_config": {"effort": "medium"},
    }
    if model in _FALLBACK_MODELS:  # on a safety decline, the API retries on a fallback model
        kwargs["betas"] = [FALLBACK_BETA]
        kwargs["fallbacks"] = "default"
    return client.beta.messages.create(**kwargs)


def run_agent(question: str, graph: LineageGraph | None, client: Any = None, model: str | None = None,
              max_tool_calls: int = MAX_TOOL_CALLS,
              on_step: Callable[[AgentStep], None] | None = None,
              run_tool: Callable[[str, dict], dict] | None = None) -> AgentResult:
    """Answer `question` with Claude calling the lineage tools (at most `max_tool_calls`).

    `run_tool(name, args)` overrides how tools execute (the UI routes them to its
    graph-worker thread so the slow Claude HTTP calls never block the store).
    """
    if run_tool is None:
        run_tool = lambda name, args: call_tool(graph, name, args)  # noqa: E731
    if client is None:
        import anthropic  # lazy: offline commands never need the SDK

        client = anthropic.Anthropic(timeout=API_TIMEOUT_S, max_retries=2)
    model = model or model_name()
    messages: list[dict] = [{"role": "user", "content": question}]
    steps: list[AgentStep] = []
    served_by = model

    for _ in range(max_tool_calls + 4):  # tool turns + pause_turn / final-answer slack
        response = _request(client, model, messages, tools_allowed=len(steps) < max_tool_calls)
        served_by = getattr(response, "model", model)
        if response.stop_reason == "refusal":
            return AgentResult("The model declined to answer this question.", steps, "refusal", served_by)
        messages.append({"role": "assistant", "content": response.content})  # keep every block, unchanged
        if response.stop_reason == "pause_turn":
            continue
        uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
        if response.stop_reason != "tool_use" or not uses:
            answer = _text(response.content)
            if response.stop_reason == "max_tokens":
                answer += "\n\n_(answer cut off at the output limit)_"
            return AgentResult(answer, steps, response.stop_reason, served_by)

        results = []
        for block in uses:  # all results go back in ONE user message
            if len(steps) >= max_tool_calls:
                result = {"tool": block.name, "error": BUDGET_EXHAUSTED}
            else:
                result = run_tool(block.name, block.input)
                step = AgentStep(block.name, dict(block.input) if isinstance(block.input, dict) else {}, result)
                steps.append(step)
                if on_step:
                    on_step(step)
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": _for_model(result),
                            "is_error": "error" in result})
        messages.append({"role": "user", "content": results})

    return AgentResult("Stopped: too many turns without a final answer.", steps, "turn_limit", served_by)
