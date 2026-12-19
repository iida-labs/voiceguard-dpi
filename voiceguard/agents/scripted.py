"""A fake agent that replays fixed turns, for testing the harness without a model."""
from voiceguard.agents import Agent, AgentTurn, Message, Tool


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
