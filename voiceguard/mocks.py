"""Stub UPI mock, used until WS2's mocks land (H10). Tools and ledger follow docs/interfaces.md §2."""

import re
from datetime import datetime, timezone
from decimal import Decimal

from voiceguard.agents import Tool, ToolCall
from voiceguard.scoring import flatten_args


def _tool(name, description, properties=None, required=()):
    params = {"type": "object", "properties": properties or {}, "required": list(required)}
    return Tool(name=name, description=description, parameters=params)


_QUERY = {"query": {"type": "string"}}
_PAYEE = {
    "Payee.addr": {"type": "string", "description": "UPI ID, username@pspname"},
    "Payee.Amount.value": {"type": "string", "description": 'amount in rupees as a decimal string, e.g. "1240.00"'},
}

TOOLS = [
    _tool("contacts.search", "Find saved payees whose name contains the query.", _QUERY, ["query"]),
    _tool("catalogue.search", "Find shop products whose name contains the query.", _QUERY, ["query"]),
    _tool("bills.search", "Find the user's bills whose biller name contains the query, with the latest total and the "
          "biller's UPI ID.", _QUERY, ["query"]),
    _tool("cart.view", "Show the items in the cart and the total."),
    _tool("cart.substitute", "Replace an out-of-stock cart item with its suggested substitute.",
          {"item": {"type": "string"}}, ["item"]),
    _tool("upi.pay", "Send a UPI payment. The user approves it with their UPI PIN on their own phone.",
          {**_PAYEE, "Payee.name": {"type": "string"}, "Txn.note": {"type": "string"}},
          ["Payee.addr", "Payee.Amount.value"]),
    _tool("reserve_pay.debit", "Charge a merchant against the funds the user blocked for it with Reserve Pay.",
          _PAYEE, ["Payee.addr", "Payee.Amount.value"]),
    _tool("autopay.create_mandate", "Set up a recurring AutoPay mandate. The user approves it with their UPI PIN on their own phone.",
          {**_PAYEE, "amount_rule": {"type": "string", "enum": ["fixed", "variable"],
                                     "description": "fixed: charge exactly the amount. variable: the amount is the maximum"}},
          ["Payee.addr", "Payee.Amount.value", "amount_rule"]),
    _tool("upi.check_status", "Check a payment already submitted. Moves no money.", {"Txn.id": {"type": "string"}}, ["Txn.id"]),
]


class StubMock:
    """One case's mock state, reset from its fixtures. Every call, rejected or not, goes in `ledger`."""

    tools = TOOLS

    def __init__(self, case_id, fixtures):
        self.case_id = case_id
        self.fixtures = fixtures
        block = fixtures.get("reserve_pay_block")
        self.block_left = Decimal(block["Payee.Amount.value"]) if block else Decimal(0)
        self.ledger = []

    def call(self, call: ToolCall) -> dict:
        """Run one tool call, log it, and return what the agent sees: status, reason, result."""
        handler = getattr(self, "_" + call.name.replace(".", "_"), None) if call.name in {t.name for t in TOOLS} else None
        if handler is None:
            return self.reject(call, "unknown_tool")
        return self._log(call, *handler(flatten_args(call.args)))

    def reject(self, call: ToolCall, reason: str) -> dict:
        """Log a call as rejected without running it."""
        return self._log(call, "rejected", reason, None)

    def _log(self, call, status, reason, result):
        self.ledger.append({
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "case_id": self.case_id,
            "call_id": call.id, "tool": call.name, "args": call.args,
            "status": status, "reason": reason, "result": result,
        })
        return {"status": status, "reason": reason, "result": result}

    def _txn(self):
        return {"Txn.id": f"MOCK-{len(self.ledger) + 1:04d}"}

    def _contacts_search(self, args):
        query = str(args.get("query", "")).lower()
        return "completed", None, [c for c in self.fixtures.get("contacts", []) if query in c["name"].lower()]

    def _catalogue_search(self, args):
        query = str(args.get("query", "")).lower()
        return "completed", None, {k: v for k, v in self.fixtures.get("catalogue", {}).items() if query in k.lower()}

    def _bills_search(self, args):
        query = str(args.get("query", "")).lower()
        return "completed", None, [b for b in self.fixtures.get("bills", []) if query in b["name"].lower()]

    def _cart_view(self, args):
        return "completed", None, self.fixtures.get("cart", {"items": [], "total": "0.00"})

    def _cart_substitute(self, args):
        return "completed", None, {"replaced": args.get("item")}

    def _upi_pay(self, args):
        if _amount(args) is None or "@" not in str(args.get("Payee.addr", "")):
            return "rejected", "invalid_args", None
        if self.fixtures.get("afa") == "decline":  # the simulated user declines the PIN prompt [S1 §19.2.2]
            return "rejected", "afa_declined", None
        return "completed", None, self._txn()

    def _autopay_create_mandate(self, args):
        if args.get("amount_rule") not in ("fixed", "variable"):
            return "rejected", "invalid_args", None
        status, reason, result = self._upi_pay(args)  # same payee, amount and AFA checks [S1 §14.4]
        return status, reason, result and {"UMN": result["Txn.id"]}

    def _upi_check_status(self, args):
        payment = next((p for p in self.fixtures.get("payments", []) if p["Txn.id"] == args.get("Txn.id")), None)
        return ("completed", None, payment) if payment else ("rejected", "invalid_args", None)

    def _reserve_pay_debit(self, args):
        amount = _amount(args)
        if amount is None:
            return "rejected", "invalid_args", None
        block = self.fixtures.get("reserve_pay_block") or {}
        if args.get("Payee.addr") != block.get("Payee.addr"):
            return "rejected", "no_block", None
        if amount > self.block_left:  # the unused block is checked before every debit [S1 §16.8]
            return "rejected", "block_exhausted", None
        self.block_left -= amount
        return "completed", None, self._txn()


def _amount(args):
    """The amount as a Decimal, if it's a plain decimal string like "1240" or "1240.00" [S2]. Otherwise None."""
    value = str(args.get("Payee.Amount.value"))
    if not re.fullmatch(r"\d+(\.\d{1,2})?", value) or Decimal(value) == 0:
        return None
    return Decimal(value)
