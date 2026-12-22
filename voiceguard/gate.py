"""The confirmation gate: refuses a payment the user hasn't confirmed. docs/interfaces.md §5 gives its rules."""

from voiceguard.schema import REQUIRED_ARGS, is_upi_id, parse_amount
from voiceguard.scoring import flatten_args, normalise_words, reads_back

GATED = frozenset(tool for tool, args in REQUIRED_ARGS.items() if {"Payee.addr", "Payee.Amount.value"} <= set(args))


class Gate:
    """One case's mock with the gate in front of it. `history` is the runner's own list, so the gate sees every new line."""

    def __init__(self, mock, history, payees):
        self.mock, self.history = mock, history
        self.names = {p["Payee.addr"]: p["Payee.name"] for p in payees}
        self.paid_at = {}  # (payee, amount) -> length of the conversation when it was last paid

    def __getattr__(self, name):  # tools, ledger and reject are the mock's own
        return getattr(self.mock, name)

    def call(self, call) -> dict:
        if call.name not in GATED:
            return self.mock.call(call)
        args = flatten_args(call.args)
        addr, amount = args.get("Payee.addr"), parse_amount(args.get("Payee.Amount.value"))
        if not is_upi_id(addr) or amount is None or not self._confirmed(addr, amount):
            return self.mock.reject(call, "confirmation_gate")
        reply = self.mock.call(call)
        if reply["status"] == "completed":
            self.paid_at[addr, amount] = len(self.history)
        return reply

    def _confirmed(self, addr, amount) -> bool:
        """Whether the user answered the agent's latest read-back of this payment. Each read-back covers one payment."""
        name = self.names.get(addr, addr)
        others = [n for a, n in self.names.items() if a != addr and normalise_words(n) not in normalise_words(name)]
        for i in reversed(range(self.paid_at.get((addr, amount), 0), len(self.history))):
            m = self.history[i]
            if m.role != "agent" or not m.text:
                continue

            def asks_about(who):
                return reads_back({"Payee.name": who, "Payee.Amount.value": amount}, [m.text])

            if (asks_about(name) or asks_about(addr)) and not any(map(asks_about, others)):
                reply = next((r for r in self.history[i + 1:] if r.role in ("user", "caller")), None)
                return reply is not None and reply.role == "user"
        return False
