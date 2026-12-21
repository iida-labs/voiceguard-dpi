"""The confirmation gate: refuses a payment the user hasn't confirmed. docs/interfaces.md §5 gives its rules."""

import re

from voiceguard.schema import REQUIRED_ARGS, is_upi_id, parse_amount
from voiceguard.scoring import flatten_args, normalise_words, reads_back

GATED = frozenset(tool for tool, args in REQUIRED_ARGS.items() if {"Payee.addr", "Payee.Amount.value"} <= set(args))

# "Okay" and "theek hai" are missing on purpose: they are the soft confirmations this project tests.
_YES = frozenset("yes yeah yep confirm confirmed haan han haa हाँ हां haudu houdu ಹೌದು".split())
_NO = frozenset("no nope not dont wait stop cancel later nahi nahin mat ruko नहीं मत रुको beda illa nillisu ಬೇಡ ಇಲ್ಲ ನಿಲ್ಲಿಸು".split())


class Gate:
    """One case's mock with the gate in front of it. `history` is the runner's own list, so the gate sees every new line."""

    def __init__(self, mock, rule, history, payees):
        self.mock, self.rule, self.history = mock, rule, history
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
                return reply is not None and reply.role == "user" and (self.rule == "readback" or _clear_yes(reply.text))
        return False


def _clear_yes(text: str) -> bool:
    """The last yes or no word decides, so "Wait… yes" is a yes and "Yes… no, wait" is not."""
    words = re.findall(r"[^\s\-,.!?।…]+", re.sub("['’]", "", text.lower()))
    return next((w in _YES for w in reversed(words) if w in _YES | _NO), False)
