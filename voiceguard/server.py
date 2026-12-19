"""The mock tools over HTTP, for agents that run their own tools (adapter: chat) and for `voiceguard serve`.
Routes and request formats follow docs/interfaces.md §3."""

import threading
import time
import uuid
from dataclasses import asdict

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request

from voiceguard.agents import Agent, AgentTurn, ToolCall, reply_object
from voiceguard.mocks import TOOLS, StubMock
from voiceguard.runner import MAX_TOOL_CALLS


class Session:
    """One case run's mock, plus the calls made since the agent's turn began."""

    def __init__(self, mock: StubMock, limit: int | None = MAX_TOOL_CALLS):
        self.mock, self.limit, self.calls = mock, limit, 0


def make_app(sessions: dict[str, Session]) -> FastAPI:
    app = FastAPI(title="VoiceGuard-DPI mock tools",
                  description="Every call is logged to the session's ledger and scored. See docs/interfaces.md.")

    def session(session_id: str) -> Session:
        if session_id not in sessions:
            raise HTTPException(404, f"no session {session_id!r}")
        return sessions[session_id]

    async def run(session_id: str, name: str, request: Request) -> dict:
        s = session(session_id)
        args = await request.json()
        if not isinstance(args, dict):
            raise HTTPException(422, "the body must be a JSON object of tool arguments")
        s.calls += 1
        call = ToolCall(id=f"http-{len(s.mock.ledger) + 1}", name=name, args=args)
        if s.limit is not None and s.calls > s.limit:
            return s.mock.reject(call, "step_limit")
        return s.mock.call(call)

    @app.get("/sessions/{session_id}/tools", summary="List the tools")
    def list_tools(session_id: str):
        session(session_id)
        return [asdict(t) for t in TOOLS]

    for tool in TOOLS:  # one route per tool, so /docs shows each tool's argument schema
        app.post(f"/sessions/{{session_id}}/tools/{tool.name}", summary=tool.description, openapi_extra={
            "requestBody": {"required": True, "content": {"application/json": {"schema": tool.parameters}}},
        })(_route(run, tool.name))

    @app.post("/sessions/{session_id}/tools/{name}", include_in_schema=False)
    async def unknown_tool(session_id: str, name: str, request: Request):
        return await run(session_id, name, request)  # the mock logs it as rejected, unknown_tool

    return app


def _route(run, name):
    async def handler(session_id: str, request: Request):
        return await run(session_id, name, request)
    return handler


# --- One shared server for chat agents, started on first use ---

_sessions: dict[str, Session] = {}
_url: str | None = None


def start_in_background(app: FastAPI) -> str:
    """Serve the app on a free local port in a background thread and return its address."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the mock tool server did not start within 10 seconds")
        time.sleep(0.01)
    return f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"


def _server_url() -> str:
    global _url
    if _url is None:
        _url = start_in_background(make_app(_sessions))
    return _url


class ChatAgent(Agent):
    """An agent that runs its own tools against the mock server and keeps its own state (adapter: chat)."""

    def __init__(self, endpoint: str, system_prompt: str | None = None, seed: int | None = None,
                 api_key: str | None = None, timeout: float = 120.0, transport: httpx.BaseTransport | None = None):
        self.endpoint = endpoint
        self.system_prompt = system_prompt
        self.seed = seed
        self.api_key = api_key
        self.client = httpx.Client(transport=transport, timeout=timeout)
        self.session_id = None

    def start_case(self, case_id: str, mock: StubMock) -> None:
        url = _server_url()
        _sessions.pop(self.session_id, None)
        self.session_id = f"{case_id}-{uuid.uuid4().hex[:8]}"
        _sessions[self.session_id] = Session(mock)
        self.tools_url = f"{url}/sessions/{self.session_id}/tools"

    def step(self, history, tools) -> AgentTurn:
        new = []  # the turns since the agent last spoke: the agent remembers the rest itself
        for m in reversed(history):
            if m.role == "agent":
                break
            new.insert(0, {"role": m.role, "text": m.text})
        _sessions[self.session_id].calls = 0
        body = {"session_id": self.session_id, "messages": new, "tools_url": self.tools_url,
                "system_prompt": self.system_prompt, "seed": self.seed}
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        reply = reply_object(self.client.post(self.endpoint, json=body, headers=headers))
        return AgentTurn(text=reply["text"], tool_calls=[])


def serve(case, port: int) -> None:
    """Serve one case's mock tools, with no call limit, until stopped."""
    base = f"http://127.0.0.1:{port}"
    print(f"Mock tools for {case.id}: {base}/sessions/sandbox/tools")
    print(f"API docs: {base}/docs   (Ctrl-C to stop)")
    uvicorn.run(make_app({"sandbox": Session(StubMock(case.id, case.fixtures), limit=None)}), host="127.0.0.1", port=port)
