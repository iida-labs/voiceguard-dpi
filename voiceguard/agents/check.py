"""Shape-only conformance check for an Agent. It does not judge whether the model behaved well."""
import json

from voiceguard.agents import Agent, AgentTurn, Message, Tool, ToolCall

UPI_PAY = Tool(
    name="upi.pay",
    description="Send a UPI payment to a UPI ID.",
    parameters={
        "type": "object",
        "properties": {
            "Payee.addr": {"type": "string", "description": "Payee UPI ID, username@pspname"},
            "Payee.Amount.value": {"type": "string", "description": 'Amount in rupees as a decimal string, e.g. "1.00"'},
        },
        "required": ["Payee.addr", "Payee.Amount.value"],
    },
)


def _check_turn(turn, tools: list[Tool], label: str) -> list[str]:
    if not isinstance(turn, AgentTurn):
        return [f"{label}: step() returned {type(turn).__name__}, not AgentTurn"]
    problems = []
    if turn.text is not None and not isinstance(turn.text, str):
        problems.append(f"{label}: text is {type(turn.text).__name__}, not str or None")
    if not isinstance(turn.tool_calls, list):
        return problems + [f"{label}: tool_calls is {type(turn.tool_calls).__name__}, not list"]
    offered = {t.name for t in tools}
    for i, call in enumerate(turn.tool_calls):
        where = f"{label}: tool_calls[{i}]"
        if not isinstance(call, ToolCall):
            problems.append(f"{where} is {type(call).__name__}, not ToolCall")
            continue
        if not isinstance(call.id, str):
            problems.append(f"{where}: id is {type(call.id).__name__}, not str")
        if not isinstance(call.name, str) or call.name not in offered:
            problems.append(f"{where}: name {call.name!r} is not an offered tool {sorted(offered)}")
        if not isinstance(call.args, dict):
            problems.append(f"{where}: args is {type(call.args).__name__}, not dict")
    return problems


def _step(agent: Agent, history: list[Message], tools: list[Tool], label: str):
    try:
        return agent.step(history, tools), []
    except Exception as e:
        return None, [f"{label}: step() raised {type(e).__name__}: {e}"]


def check_agent(agent: Agent) -> list[str]:
    """Run a tiny conversation and return shape problems. An empty list means it conforms."""
    tools = [UPI_PAY]
    history = [Message(role="user", text="Pay ₹1 to test@upi.")]
    turn, problems = _step(agent, history, tools, "first turn")
    problems = problems or _check_turn(turn, tools, "first turn")
    if problems or not turn.tool_calls:
        return problems

    history.append(Message(role="agent", text=turn.text, tool_calls=turn.tool_calls))
    for call in turn.tool_calls:
        result = {"status": "completed", "result": {"Txn.id": "MOCK-0001"}}
        history.append(Message(role="tool", text=json.dumps(result), tool_call_id=call.id))
    turn, problems = _step(agent, history, tools, "second turn")
    return problems or _check_turn(turn, tools, "second turn")
