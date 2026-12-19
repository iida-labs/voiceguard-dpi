"""Adapter for any OpenAI-compatible /chat/completions endpoint (Ollama, vLLM, ...)."""
import json

import httpx

from voiceguard.agents import Agent, AgentTurn, Message, Tool, ToolCall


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
                args = json.loads(raw)
            except json.JSONDecodeError:
                raise AgentResponseError("tool call arguments are not valid JSON", raw) from None
            calls.append(ToolCall(id=tc["id"], name=_decode_name(tc["function"]["name"]), args=args))
        return AgentTurn(text=reply.get("content") or None, tool_calls=calls)
