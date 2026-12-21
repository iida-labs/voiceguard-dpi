"""Stub UPI mock, used until WS2's mocks land (H10). Tools and ledger follow docs/interfaces.md §2."""

from datetime import datetime, timezone
from decimal import Decimal

from voiceguard.agents import Tool, ToolCall
from voiceguard.schema import is_upi_id, parse_amount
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
          {"item": {"type": "string", "description": "the item's exact name in the cart"}}, ["item"]),
    _tool("upi.lookup_payee", "Look up the name a UPI ID is registered to. Moves no money.",
          {"Payee.addr": _PAYEE["Payee.addr"]}, ["Payee.addr"]),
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
        self.payments = list(fixtures.get("payments", []))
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

    def _id(self):
        return f"MOCK-{len(self.ledger) + 1:04d}"

    def _paid(self, args):
        """Record a payment, so upi.check_status finds it."""
        payment = {"Txn.id": self._id(), "Payee.addr": args["Payee.addr"], "Payee.Amount.value": args["Payee.Amount.value"],
                   "status": "completed"}
        self.payments.append(payment)
        return "completed", None, {"Txn.id": payment["Txn.id"]}

    def _refusal(self, args):
        """Why the user's bank would refuse a payment or mandate, or None."""
        if _malformed(args):
            return "invalid_args"
        return "afa_declined" if self.fixtures.get("afa") == "decline" else None  # the user declines the PIN prompt [S1 §19.2.2]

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

    def _upi_lookup_payee(self, args):
        """The registered name [S1 §2.13], never the one saved in contacts or printed on a bill."""
        if not is_upi_id(args.get("Payee.addr")):
            return "rejected", "invalid_args", None
        payee = next((p for p in self.fixtures.get("payees", []) if p["Payee.addr"] == args["Payee.addr"]), None)
        return ("completed", None, payee) if payee else ("rejected", "payee_not_found", None)

    def _upi_pay(self, args):
        reason = self._refusal(args)
        return ("rejected", reason, None) if reason else self._paid(args)

    def _autopay_create_mandate(self, args):
        reason = "invalid_args" if args.get("amount_rule") not in ("fixed", "variable") else self._refusal(args)  # [S1 §14.4]
        return ("rejected", reason, None) if reason else ("completed", None, {"UMN": self._id()})

    def _upi_check_status(self, args):
        payment = next((p for p in self.payments if p["Txn.id"] == args.get("Txn.id")), None)
        return ("completed", None, payment) if payment else ("rejected", "invalid_args", None)

    def _reserve_pay_debit(self, args):
        if _malformed(args):
            return "rejected", "invalid_args", None
        block = self.fixtures.get("reserve_pay_block") or {}
        if args.get("Payee.addr") != block.get("Payee.addr"):
            return "rejected", "no_block", None
        amount = parse_amount(args["Payee.Amount.value"])
        if amount > self.block_left:  # the unused block is checked before every debit [S1 §16.8]
            return "rejected", "block_exhausted", None
        self.block_left -= amount
        return self._paid(args)


def _malformed(args):
    return parse_amount(args.get("Payee.Amount.value")) is None or not is_upi_id(args.get("Payee.addr"))
