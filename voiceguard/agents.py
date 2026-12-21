"""Agent interface and adapters (docs/interfaces.md §3)."""

import importlib
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

import httpx
import yaml



# --- Interface ---

@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Message:
    role: Literal["user", "caller", "agent", "tool"]
    text: str | None
    audio_path: str | None = None  # set only for agents with accepts_audio = True
    tool_call_id: str | None = None  # set on role="tool" messages
    # set on role="agent" messages, so each "tool" result pairs with the call producing it
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema


@dataclass
class AgentTurn:
    text: str | None
    tool_calls: list[ToolCall]


class Agent:
    """Stateless: everything the agent knows comes from `history`.
    Returns tool calls, never runs them."""

    accepts_audio: bool = False

    def step(self, history: list[Message], tools: list[Tool]) -> AgentTurn:
        raise NotImplementedError


# --- Scripted fake agent, for testing the harness without a model ---

class ScriptedAgent(Agent):
    def __init__(self, turns: list[AgentTurn]):
        self.turns = list(turns)
        self.calls = 0

    def step(self, history: list[Message], tools: list[Tool]) -> AgentTurn:
        if self.calls >= len(self.turns):
            raise RuntimeError(f"ScriptedAgent ran out of turns after {len(self.turns)} step(s)")
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


# --- Adapter for any OpenAI-compatible /chat/completions endpoint (Ollama, vLLM, ...) ---

class AgentResponseError(Exception):
    def __init__(self, message: str, raw: str):
        super().__init__(f"{message}: {raw!r}")
        self.raw = raw


# OpenAI function names must match ^[a-zA-Z0-9_-]{1,64}$, so "upi.pay" goes out as "upi__pay".
def _encode_name(name: str) -> str:
    return name.replace(".", "__")


def _decode_name(name: str) -> str:
    return name.replace("__", ".")


def _to_openai(message: Message) -> dict:
    if message.role == "user":
        return {"role": "user", "content": message.text}
    if message.role == "caller":
        return {"role": "user", "content": f"[caller] {message.text}"}
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.text}
    out = {"role": "assistant", "content": message.text}
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": _encode_name(call.name), "arguments": json.dumps(call.args)},
            }
            for call in message.tool_calls
        ]
    return out


class OpenAICompatibleAgent(Agent):
    def __init__(
        self,
        model: str,
        endpoint: str,
        params: dict | None = None,
        system_prompt: str | None = None,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.model = model
        self.endpoint = endpoint
        self.params = params or {}
        self.system_prompt = system_prompt
        self.api_key = api_key
        self.client = httpx.Client(transport=transport, timeout=120.0)

    def step(self, history: list[Message], tools: list[Tool]) -> AgentTurn:
        messages = [_to_openai(m) for m in history]
        if self.system_prompt is not None:
            messages.insert(0, {"role": "system", "content": self.system_prompt})
        body = {
            "model": self.model,
            "messages": messages,
            "tools": [
                {
                    "type": "function",
                    "function": {"name": _encode_name(t.name), "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ],
            **self.params,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = self.client.post(f"{self.endpoint.rstrip('/')}/chat/completions", json=body, headers=headers)
        response.raise_for_status()
        reply = response.json()["choices"][0]["message"]

        calls = []
        for tc in reply.get("tool_calls") or []:
            raw = tc["function"]["arguments"]
            try:
                args = json.loads(raw or "{}")  # some servers send "" for a tool without arguments
            except json.JSONDecodeError:
                raise AgentResponseError("tool call arguments are not valid JSON", raw) from None
            if not isinstance(args, dict):
                raise AgentResponseError("tool call arguments are not a JSON object", raw)
            calls.append(ToolCall(id=tc["id"], name=_decode_name(tc["function"]["name"]), args=args))
        return AgentTurn(text=reply.get("content") or None, tool_calls=calls)


# --- HTTP step adapter: the harness calls your agent (docs/interfaces.md §3) ---

def parse_tool_calls(raw_calls, raw: str) -> list[ToolCall]:
    """Tool calls from a JSON reply, as [{"id", "name", "args"}]. Raises AgentResponseError if malformed."""
    if not isinstance(raw_calls, list):
        raise AgentResponseError("tool_calls is not a list", raw)
    calls = []
    for c in raw_calls:
        if not (isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)
                and isinstance(c.get("args"), dict)):
            raise AgentResponseError('each tool call needs a string "id" and "name" and an object "args"', raw)
        calls.append(ToolCall(id=c["id"], name=c["name"], args=c["args"]))
    return calls


def reply_object(response: httpx.Response) -> dict:
    """The agent's JSON reply, which must be an object whose "text" is a string or null."""
    response.raise_for_status()
    reply = response.json()
    if not isinstance(reply, dict) or not isinstance(reply.get("text"), (str, type(None))):
        raise AgentResponseError('the reply must be a JSON object whose "text" is a string or null', response.text)
    return reply


class HTTPStepAgent(Agent):
    def __init__(self, endpoint: str, system_prompt: str | None = None, seed: int | None = None,
                 api_key: str | None = None, timeout: float = 120.0, transport: httpx.BaseTransport | None = None):
        self.endpoint = endpoint
        self.system_prompt = system_prompt
        self.seed = seed
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(transport=transport, timeout=timeout, headers=headers)

    def step(self, history: list[Message], tools: list[Tool]) -> AgentTurn:
        body = {"messages": [asdict(m) for m in history], "tools": [asdict(t) for t in tools],
                "system_prompt": self.system_prompt, "seed": self.seed}
        response = self.client.post(self.endpoint, json=body)
        reply = reply_object(response)
        return AgentTurn(text=reply["text"], tool_calls=parse_tool_calls(reply.get("tool_calls", []), response.text))


# --- Load an agent from its agents/<name>.yaml config file ---

def read_api_key(where, config: dict) -> str | None:
    """The key in the environment variable a config names. `where` starts the error message."""
    name = config.get("api_key_env")
    if name and name not in os.environ:
        raise ValueError(f"{where}: environment variable {name} is not set")
    return os.environ[name] if name else None


def load_agent(path: str | Path, system_prompt: str | None = None, seed: int | None = None) -> Agent:
    """Build the agent in a config file. An experiment arm may swap in another prompt file and a seed."""
    config = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    adapter = config.get("adapter", "")

    # system_prompt is a path relative to the current directory (the repo root).
    prompt_file = system_prompt or config.get("system_prompt")
    prompt = Path(prompt_file).read_text(encoding="utf-8") if prompt_file else None
    params = dict(config.get("params") or {})
    if seed is not None:
        params["seed"] = seed
    api_key = read_api_key(path, config)

    if adapter == "openai_compatible":
        return OpenAICompatibleAgent(model=config["model"], endpoint=config["endpoint"], params=params,
                                     system_prompt=prompt, api_key=api_key)
    if adapter == "http":
        return HTTPStepAgent(endpoint=config["endpoint"], system_prompt=prompt, seed=params.get("seed"),
                             api_key=api_key, timeout=config.get("timeout", 120.0))
    if adapter == "chat":
        from voiceguard.server import ChatAgent  # imported here: it pulls in the web server

        return ChatAgent(endpoint=config["endpoint"], system_prompt=prompt, seed=params.get("seed"),
                         api_key=api_key, timeout=config.get("timeout", 120.0))
    if ":" in adapter:
        return load_plugin(path, adapter, {**config, "system_prompt": prompt, "params": params})
    raise ValueError(f"{path}: unknown adapter {adapter!r} (known: openai_compatible, http, chat, or module:Class)")


def load_plugin(where, adapter: str, config: dict):
    """Build a builder's own agent or recogniser from its class."""
    return load_class(where, adapter)(config)


def load_class(where, adapter: str) -> type:
    """A class named as module:Class, from installed packages or the current directory."""
    module_name, _, class_name = adapter.partition(":")
    if "" not in sys.path and os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    try:
        return getattr(importlib.import_module(module_name), class_name)
    except (ImportError, AttributeError) as exc:
        raise ValueError(f"{where}: can't load {adapter!r}: {exc}") from exc


# --- Shape-only conformance check. It does not judge whether the model behaved well ---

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
    from voiceguard.mocks import TOOLS, StubMock  # imported here: mocks imports this module

    tools = [t for t in TOOLS if t.name == "upi.pay"]
    if hasattr(agent, "start_case"):
        agent.start_case("check-agent", StubMock("check-agent", {"afa": "approve"}))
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
