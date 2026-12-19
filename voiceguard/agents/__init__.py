"""Agent interface (docs/interfaces.md §3)."""
from dataclasses import dataclass, field
from typing import Literal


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
    # Not in §3: the calls an agent made, set on role="agent" messages, so replayed
    # history can pair each "tool" result with the call that produced it.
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
