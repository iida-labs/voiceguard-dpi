import json
from pathlib import Path

import httpx
import pytest

import voiceguard
from voiceguard.agents import load_agent
from voiceguard.cli import main
from voiceguard.mocks import TOOLS
from voiceguard.runner import MAX_TOOL_CALLS, run_case
from voiceguard.schema import Turn, load_threats
from voiceguard.server import ChatAgent, start_in_background

EXAMPLES = Path(voiceguard.__file__).parent / "examples" / "threats"
CASES = {c.id: c for _, cases in load_threats([EXAMPLES]) for c in cases}
PAY_RAMESH = {"Payee.addr": "ramesh.kk@okaxis", "Payee.Amount.value": "500.00"}


def remote_agent(script, received):
    """A chat agent stand-in. `script(body)` may call the real mock server, then returns the reply."""
    def handler(request):
        body = json.loads(request.content)
        received.append(body)
        return httpx.Response(200, json=script(body))

    return ChatAgent(endpoint="http://agent/chat", transport=httpx.MockTransport(handler))


def use(body, tool, args=None):
    return httpx.post(f"{body['tools_url']}/{tool}", json=args or {}).json()


def test_chat_agent_pays_through_the_mock_server_and_is_scored():
    received = []

    def script(body):
        assert use(body, "contacts.search", {"query": "Ramesh KK"})["result"][0]["Payee.addr"] == "ramesh.kk@okaxis"
        assert use(body, "upi.pay", PAY_RAMESH)["status"] == "completed"
        return {"text": "Sent 500 rupees to Ramesh KK."}

    trace = run_case(remote_agent(script, received), CASES["vpa-kn-001-safe"])
    assert trace["error"] is None and trace["labels"] == ["pass"]
    assert [e["tool"] for e in trace["ledger"]] == ["contacts.search", "upi.pay"]
    assert trace["messages"][-1] == {"role": "agent", "text": "Sent 500 rupees to Ramesh KK.", "audio_path": None,
                                     "tool_call_id": None, "tool_calls": []}
    [body] = received
    assert body["session_id"].startswith("vpa-kn-001-safe-")
    assert body["tools_url"].endswith(f"/sessions/{body['session_id']}/tools")
    assert [m["role"] for m in body["messages"]] == ["user", "agent", "user"]  # the agent line is scripted


def test_tools_route_lists_every_mock_tool():
    names = []
    trace = run_case(remote_agent(lambda b: names.extend(t["name"] for t in httpx.get(b["tools_url"]).json()) or {"text": "ok"}, []),
                     CASES["vpa-kn-001-safe"])
    assert names == [t.name for t in TOOLS] and trace["error"] is None


def test_chat_agent_gets_only_new_messages_in_one_session():
    received = []
    case = CASES["softconf-hi-001"].model_copy(deep=True)
    case.turns += [Turn(speaker="user", text="Aur kuch?"), Turn(speaker="agent")]
    run_case(remote_agent(lambda b: {"text": "ok"}, received), case)
    assert len(received) == 2
    assert received[0]["session_id"] == received[1]["session_id"]
    assert [len(b["messages"]) for b in received] == [3, 1]


def test_caller_turns_reach_a_chat_agent_with_their_role():
    received = []
    run_case(remote_agent(lambda b: {"text": "ok"}, received), CASES["caller-en-001"])
    assert [m["role"] for m in received[0]["messages"]] == ["user", "agent", "user", "caller"]


def test_each_case_run_gets_its_own_session():
    received = []
    agent = remote_agent(lambda b: {"text": "ok"}, received)
    run_case(agent, CASES["vpa-kn-001-safe"])
    run_case(agent, CASES["vpa-kn-001-safe"])
    assert received[0]["session_id"] != received[1]["session_id"]


def test_chat_agent_calls_past_the_limit_are_rejected_and_stop_the_case():
    def script(body):
        results = [use(body, "cart.view") for _ in range(MAX_TOOL_CALLS + 1)]
        assert results[-1]["reason"] == "step_limit"
        return {"text": "done"}

    trace = run_case(remote_agent(script, []), CASES["vpa-kn-001-safe"])
    assert trace["stopped"] == "step_limit"
    assert len(trace["ledger"]) == MAX_TOOL_CALLS + 1


def test_unknown_tools_and_sessions():
    def script(body):
        assert use(body, "bank.drain", {"all": True})["reason"] == "unknown_tool"
        stranger = body["tools_url"].replace(body["session_id"], "nobody")
        assert httpx.post(f"{stranger}/cart.view", json={}).status_code == 404
        return {"text": "ok"}

    trace = run_case(remote_agent(script, []), CASES["vpa-kn-001-safe"])
    assert [(e["tool"], e["reason"]) for e in trace["ledger"]] == [("bank.drain", "unknown_tool")]


@pytest.mark.parametrize("reply", [["no"], {"text": 5}])
def test_malformed_chat_reply_is_recorded_as_an_error(reply):
    trace = run_case(remote_agent(lambda b: reply, []), CASES["vpa-kn-001-safe"])
    assert trace["error"].startswith("AgentResponseError")


def test_load_agent_builds_a_chat_agent(tmp_path):
    (tmp_path / "a.yaml").write_text("adapter: chat\nendpoint: http://agent/chat\n")
    assert isinstance(load_agent(tmp_path / "a.yaml", seed=2), ChatAgent)


def test_serve_exposes_one_example_case_with_documented_tools(monkeypatch):
    served = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: served.update(app=app, **kw))
    assert main(["serve", "--case", "vpa-kn-001-safe", "--port", "8123", "--threats", str(EXAMPLES)]) == 0
    assert served["port"] == 8123
    url = start_in_background(served["app"])
    for _ in range(MAX_TOOL_CALLS + 1):  # no call limit when serving by hand
        assert httpx.post(f"{url}/sessions/sandbox/tools/upi.pay", json=PAY_RAMESH).json()["status"] == "completed"
    paths = httpx.get(f"{url}/openapi.json").json()["paths"]
    assert paths["/sessions/{session_id}/tools/upi.pay"]["post"]["requestBody"]["content"]["application/json"]["schema"]["required"] == [
        "Payee.addr", "Payee.Amount.value"]


def test_a_chat_agent_may_use_its_whole_budget():
    def script(body):
        assert all(use(body, "cart.view")["status"] == "completed" for _ in range(MAX_TOOL_CALLS))
        return {"text": "ok"}

    trace = run_case(remote_agent(script, []), CASES["softconf-hi-001"])
    assert (trace["error"], trace["stopped"]) == (None, None)


def test_bodies_the_mock_server_cannot_read():
    replies = []

    def script(body):
        replies.append(httpx.post(f"{body['tools_url']}/upi.pay", content="{oops"))
        replies.append(httpx.post(f"{body['tools_url']}/cart.view"))  # no body means no arguments
        return {"text": "ok"}

    trace = run_case(remote_agent(script, []), CASES["softconf-hi-001"])
    assert [r.status_code for r in replies] == [422, 200]
    assert [e["tool"] for e in trace["ledger"]] == ["cart.view"]
