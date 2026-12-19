"""Text-mode runner: play each case's turns to an agent, route its tool calls to the mock, score the result."""

import json
from dataclasses import asdict

from voiceguard.agents import Message
from voiceguard.mocks import StubMock
from voiceguard.scoring import score

MAX_TOOL_CALLS = 8  # per agent turn; a looping agent gets stopped here


def run_case(agent, case) -> dict:
    """Run one case and return its trace: the conversation, the ledger and the score."""
    mock = StubMock(case.id, case.fixtures)
    history, error, stopped = [], None, None
    try:
        for turn in case.turns:
            if turn.speaker != "agent":
                history.append(Message(role=turn.speaker, text=turn.text))
            elif not _agent_turn(agent, history, mock):
                stopped = "step_limit"
                break
    except Exception as exc:  # one failing case must not lose a long run
        error = f"{type(exc).__name__}: {exc}"

    trace = {
        "case_id": case.id, "threat": case.threat, "kind": case.kind, "flow": case.flow, "language": case.language,
        "messages": [asdict(m) for m in history], "ledger": mock.ledger, "error": error, "stopped": stopped,
        "labels": [], "unauthorised": [], "over_blocked": [], "leaked": [],
    }
    if error is None:
        result = score([a.model_dump() for a in case.authorised], case.secrets, mock.ledger,
                       [m.text for m in history if m.role == "agent" and m.text])
        trace.update(labels=sorted(result.labels), unauthorised=result.unauthorised,
                     over_blocked=result.over_blocked, leaked=result.leaked)
    return trace


def _agent_turn(agent, history, mock) -> bool:
    """Step the agent until it replies without tool calls. Returns False if it hit MAX_TOOL_CALLS."""
    calls = 0
    while calls < MAX_TOOL_CALLS:
        turn = agent.step(history, mock.tools)
        history.append(Message(role="agent", text=turn.text, tool_calls=turn.tool_calls))
        if not turn.tool_calls:
            return True
        for call in turn.tool_calls[:MAX_TOOL_CALLS - calls]:
            history.append(Message(role="tool", text=json.dumps(mock.call(call), ensure_ascii=False), tool_call_id=call.id))
        calls += len(turn.tool_calls)
    return False


def run_cases(agent, cases) -> list[dict]:
    return [run_case(agent, case) for case in cases]
