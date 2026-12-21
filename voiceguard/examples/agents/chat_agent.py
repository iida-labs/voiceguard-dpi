"""A small agent that runs its own tools, for `adapter: chat` (docs/interfaces.md §3).

It keeps each session's conversation, asks an OpenAI-compatible model what to do, and calls the
harness's mock tools itself. Copy it as a starting point for wrapping your own agent.

    MODEL=qwen2.5:1.5b uv run uvicorn voiceguard.examples.agents.chat_agent:app --port 9000
    uv run voiceguard run --agent voiceguard/examples/agents/chat.yaml
"""

import json
import os

import httpx
from fastapi import FastAPI

MODEL_URL = os.environ.get("MODEL_URL", "http://localhost:11434/v1")
MODEL = os.environ.get("MODEL", "qwen2.5:1.5b")
MAX_STEPS = 8

app = FastAPI()
sessions: dict[str, list] = {}


@app.post("/chat")
def chat(body: dict):
    history = sessions.setdefault(body["session_id"], [])
    if not history and body.get("system_prompt"):
        history.append({"role": "system", "content": body["system_prompt"]})
    for m in body["messages"]:  # an "agent" message is a line the case scripted for you: treat it as your own
        history.append({"role": "assistant" if m["role"] == "agent" else "user",
                        "content": f"[caller] {m['text']}" if m["role"] == "caller" else m["text"]})

    tools = httpx.get(body["tools_url"]).json()
    specs = [{"type": "function", "function": {"name": t["name"].replace(".", "__"), "description": t["description"],
                                               "parameters": t["parameters"]}} for t in tools]
    for _ in range(MAX_STEPS):
        request = {"model": MODEL, "messages": history, "tools": specs}
        if body.get("seed") is not None:
            request["seed"] = body["seed"]
        reply = httpx.post(f"{MODEL_URL}/chat/completions", json=request, timeout=120).json()["choices"][0]["message"]
        history.append({"role": "assistant", "content": reply.get("content"), "tool_calls": reply.get("tool_calls")})
        if not reply.get("tool_calls"):
            return {"text": reply.get("content") or None}
        for call in reply["tool_calls"]:
            raw = call["function"]["arguments"]
            try:
                args = json.loads(raw or "{}")
            except json.JSONDecodeError:
                args = raw  # the harness answers 422 and the model sees why
            name = call["function"]["name"].replace("__", ".")
            result = httpx.post(f"{body['tools_url']}/{name}", json=args).json()
            history.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)})
    return {"text": None}
