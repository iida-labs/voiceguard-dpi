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


def select_cases(case_filter, loaded) -> list:
    """The cases an experiment's filter picks out of [(Threat, [Case, ...]), ...]."""
    f = case_filter
    return [
        case
        for threat, cases in loaded
        if (f.threats is None or threat.id in f.threats) and (f.tags is None or set(f.tags) & set(threat.tags))
        for case in cases
        if (f.languages is None or case.language in f.languages) and (f.flows is None or case.flow in f.flows)
    ]


def run_experiment(experiment, cases, make_agent) -> list[dict]:
    """Run the grid: agents x arms x modes x cases x repeats. make_agent(name, system_prompt, seed) builds each agent."""
    traces = []
    for name in experiment.agents:
        for arm_name, arm in experiment.arms.items():
            for mode in experiment.modes:
                for case in cases:
                    for repeat in range(experiment.repeats):
                        seed = experiment.seed + repeat
                        trace = run_case(make_agent(name, arm.system_prompt, seed), case)
                        traces.append({"agent": name, "arm": arm_name, "mode": mode, "repeat": repeat, "seed": seed, **trace})
    return traces
