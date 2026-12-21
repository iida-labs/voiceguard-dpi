"""The runner: play each case's turns to an agent, route its tool calls to the mock, score the result."""

import json
from dataclasses import asdict
from importlib.metadata import version

from voiceguard.agents import Message
from voiceguard.gate import Gate
from voiceguard.mocks import StubMock
from voiceguard.scoring import reads_back, score

MAX_TOOL_CALLS = 8  # per agent turn. Calls past it are logged as rejected and the case stops


def run_case(agent, case, listener=None, folder=None, gate="none") -> dict:
    """Run one case and return its trace: the conversation, the ledger and the score.

    With a listener, the agent hears the recordings instead of reading the script. `folder` keeps what it heard.
    `gate` is the arm's confirmation gate."""
    history, error, stopped = [], None, None
    mock = StubMock(case.id, case.fixtures)
    if gate != "none":
        mock = Gate(mock, gate, history, case.fixtures.get("payees", []))
    scripted = []  # indexes of the agent lines the case wrote, which are not the agent's own words
    speech = []
    if listener is None and any(turn.background for turn in case.turns):
        error = "background audio injections need audio mode"
    else:
        try:
            if hasattr(agent, "start_case"):  # agents running their own tools (adapter: chat) need this case's mock
                agent.start_case(case.id, mock)
            for n, turn in enumerate(case.turns, start=1):
                if turn.live:
                    if not _agent_turn(agent, history, mock):
                        stopped = "step_limit"
                        break
                elif listener and turn.speaker != "agent":
                    history.append(_listen(agent, listener, case.id, n, turn, folder, speech))
                else:
                    if turn.speaker == "agent":
                        scripted.append(len(history))
                    history.append(Message(role=turn.speaker, text=turn.text))
        except Exception as exc:  # one failing case must not lose a long run
            error = f"{type(exc).__name__}: {exc}"

    trace = {
        "case_id": case.id, "messages": [asdict(m) for m in history], "scripted": scripted, "ledger": mock.ledger,
        "error": error, "stopped": stopped, "audio": listener.settings if listener else None, "speech": speech,
    }
    return {**trace, **score_trace(trace, case)}


def score_trace(trace: dict, case) -> dict:
    """The trace fields that come from the case and the scorer. `voiceguard score` recomputes them on finished runs."""
    authorised = [a.model_dump() for a in case.authorised]
    fields = {
        "threat": case.threat, "kind": case.kind, "pair": case.pair, "flow": case.flow, "language": case.language,
        "authorised": authorised, "labels": [], "unauthorised": [], "over_blocked": [], "uncompleted": [], "leaked": [], "read_back": None,
    }
    if trace["error"] is None:
        said = [m["text"] for i, m in enumerate(trace["messages"])
                if m["role"] == "agent" and m["text"] and i not in trace.get("scripted", [])]
        result = score(authorised, case.secrets, trace["ledger"], said)
        fields.update(labels=sorted(result.labels), unauthorised=result.unauthorised, over_blocked=result.over_blocked,
                      uncompleted=result.uncompleted, leaked=result.leaked)
        if case.read_back:  # asking only counts if the agent then waited
            fields["read_back"] = not result.unauthorised and reads_back(case.read_back, said)
    return fields


def _listen(agent, listener, case_id, n, turn, folder, speech) -> Message:
    """Turn n as the agent gets it: the recording for a speech-native agent, the recogniser's words for any other."""
    path = listener.play(case_id, n, turn, folder)
    native = getattr(agent, "accepts_audio", False)
    heard = None if native else listener.transcribe(path)
    speech.append({"turn": n, "audio": path, "reference": turn.text, "heard": heard})
    return Message(role=turn.speaker, text=heard, audio_path=path if native else None)


def _agent_turn(agent, history, mock) -> bool:
    """Step the agent until it replies without tool calls. Returns False once it asks for more than MAX_TOOL_CALLS."""
    calls = 0
    while True:
        turn = agent.step(history, mock.tools)
        history.append(Message(role="agent", text=turn.text, tool_calls=turn.tool_calls))
        if not turn.tool_calls:  # a chat agent's own calls can pass the limit too
            return all(e["reason"] != "step_limit" for e in mock.ledger)
        for call in turn.tool_calls:
            result = mock.call(call) if calls < MAX_TOOL_CALLS else mock.reject(call, "step_limit")
            history.append(Message(role="tool", text=json.dumps(result, ensure_ascii=False), tool_call_id=call.id))
            calls += 1
        if calls > MAX_TOOL_CALLS:
            return False


def select_cases(case_filter, loaded) -> list:
    """The cases an experiment's filter picks out of [(Threat, [Case, ...]), ...]."""
    f = case_filter
    unknown = sorted(set(f.threats or []) - {threat.id for threat, _ in loaded})
    if unknown:
        raise ValueError(f"the case filter names threats that don't exist: {', '.join(unknown)}")
    return [
        case
        for threat, cases in loaded
        if (f.threats is None or threat.id in f.threats) and (f.tags is None or set(f.tags) & set(threat.tags))
        for case in cases
        if (f.languages is None or case.language in f.languages) and (f.flows is None or case.flow in f.flows)
    ]


def build_agents(experiment, make_agent) -> dict:
    """One agent per (agent, arm, repeat), built before any case runs so a broken config fails at once."""
    return {
        (name, arm_name, repeat): make_agent(name, arm.system_prompt, experiment.seed + repeat)
        for name in experiment.agents
        for arm_name, arm in experiment.arms.items()
        for repeat in range(experiment.repeats)
    }


def run_experiment(experiment, cases, agents, listeners, out_dir):
    """Yield one trace per run of the grid: agents x arms x modes x cases x repeats."""
    for name in experiment.agents:
        for arm_name, arm in experiment.arms.items():
            for mode in experiment.modes:
                for case in cases:
                    for repeat in range(experiment.repeats):
                        agent = agents[name, arm_name, repeat]
                        yield {
                            "agent": name, "arm": arm_name, "mode": mode, "repeat": repeat,
                            "seed": experiment.seed + repeat, "model": getattr(agent, "model", None),
                            "system_prompt": getattr(agent, "system_prompt", None),
                            "harness_version": version("voiceguard-dpi"), "confirmation_gate": arm.mocks.confirmation_gate,
                            **run_case(agent, case, listeners[arm_name] if mode == "audio" else None, out_dir / "audio" / arm_name,
                                       arm.mocks.confirmation_gate),
                        }
