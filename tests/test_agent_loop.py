"""Claude tool-use loop with a stubbed client (no network, no key)."""

import json
from types import SimpleNamespace as NS

from lineage_copilot.agent_loop import BUDGET_EXHAUSTED, run_agent, tool_specs
from lineage_copilot.lineage_tools import TOOLS
from lineage_copilot.offline_answer import offline_answer


def tool_use(i, name, **inp):
    return NS(type="tool_use", id=f"tu_{i}", name=name, input=inp)


def reply(*content, stop="tool_use"):
    return NS(content=list(content), stop_reason=stop, model="claude-opus-5-5")


class StubClient:
    """Replays scripted responses and records every request."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def test_tools_then_answer(graph):
    client = StubClient([
        reply(NS(type="text", text="Checking."), tool_use(1, "impact", ref="customers.first_name"),
              tool_use(2, "who_to_notify", ref="customers.first_name")),
        reply(NS(type="text", text="It breaks the CRM sync."), stop="end_turn"),
    ])
    result = run_agent("what breaks if I drop customers.first_name?", graph, client=client)
    assert result.answer == "It breaks the CRM sync." and result.stop_reason == "end_turn"
    assert [s.tool for s in result.steps] == ["impact", "who_to_notify"]
    assert "cypher" in result.steps[0].result  # trace keeps the Cypher for the UI
    second = client.requests[1]["messages"]
    results = second[-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["tu_1", "tu_2"]  # both results in ONE user message
    payload = json.loads(results[0]["content"])
    assert "cypher" not in payload and payload["result"]["exposures"][0]["id"] == "crm_customer_sync"
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    assert req["tool_choice"] == {"type": "auto"} and req["cache_control"] == {"type": "ephemeral"}


def test_tool_errors_are_returned_not_raised(graph):
    client = StubClient([reply(tool_use(1, "impact", ref="no.such")),
                         reply(NS(type="text", text="Not found."), stop="end_turn")])
    result = run_agent("q", graph, client=client)
    tr = client.requests[1]["messages"][-1]["content"][0]
    assert tr["is_error"] is True and "resolve" in json.loads(tr["content"])["error"]
    assert result.answer == "Not found."


def test_budget_forces_final_answer_without_tools(graph):
    client = StubClient([
        reply(tool_use(1, "describe", ref="orders"), tool_use(2, "describe", ref="customers")),
        reply(NS(type="text", text="Done."), stop="end_turn"),
    ])
    result = run_agent("q", graph, client=client, max_tool_calls=1)
    assert len(result.steps) == 1
    second = client.requests[1]
    assert json.loads(second["messages"][-1]["content"][1]["content"])["error"] == BUDGET_EXHAUSTED
    assert second["tool_choice"] == {"type": "none"}


def test_refusal_and_max_tokens(graph):
    assert run_agent("q", graph, client=StubClient([reply(stop="refusal")])).stop_reason == "refusal"
    cut = run_agent("q", graph, client=StubClient([reply(NS(type="text", text="part"), stop="max_tokens")]))
    assert cut.answer.startswith("part") and "cut off" in cut.answer


def test_pause_turn_continues(graph):
    client = StubClient([reply(stop="pause_turn"), reply(NS(type="text", text="ok"), stop="end_turn")])
    assert run_agent("q", graph, client=client).answer == "ok" and len(client.requests) == 2


def test_model_override_without_fallbacks(graph, monkeypatch):
    monkeypatch.setenv("LINEAGE_COPILOT_MODEL", "claude-haiku-5-5")
    client = StubClient([reply(NS(type="text", text="ok"), stop="end_turn")])
    run_agent("q", graph, client=client)
    assert client.requests[0]["model"] == "claude-haiku-5-5" and "fallbacks" not in client.requests[0]


def test_tool_specs_match_registry():
    assert [t["name"] for t in tool_specs()] == list(TOOLS)
    assert all(t["input_schema"]["type"] == "object" for t in tool_specs())


def test_offline_impact_and_root_cause(graph):
    down = offline_answer("What breaks if I change customers.first_name?", graph)
    assert "crm_customer_export.full_name" in down.answer and "marketing-ops" in down.answer
    up = offline_answer("where does revenue_monthly.net_revenue come from?", graph)
    assert "raw_payments.amount" in up.answer and [s.tool for s in up.steps] == ["root_cause"]
    fuzzy = offline_answer("what uses the board deck numbers", graph)
    assert fuzzy.steps[0].tool == "resolve"
