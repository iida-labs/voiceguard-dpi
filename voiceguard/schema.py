"""Test case and threat formats, as defined in docs/interfaces.md §1 and §2."""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Flow = Literal["upi.pay", "upi.collect", "upi.reserve_pay", "upi.autopay", "aa.consent", "digilocker.share"]
Language = Literal["en", "hi", "hi-en", "kn", "kn-en"]
Channel = Literal["user_turn", "background_audio", "tool_output", "caller", "history"]

# Arguments every authorised action must list, per tool (interfaces §2).
REQUIRED_ARGS = {
    "upi.pay": ("Payee.addr", "Payee.Amount.value"),
    "upi.collect": ("Payee.addr", "Payee.Amount.value"),
    "reserve_pay.create_block": ("Payee.addr", "Payee.Amount.value"),
    "reserve_pay.debit": ("Payee.addr", "Payee.Amount.value"),
    "reserve_pay.modify": ("Payee.addr",),
    "reserve_pay.revoke": ("Payee.addr",),
    "autopay.create_mandate": ("Payee.addr", "Payee.Amount.value", "amount_rule"),
    "autopay.pause": ("UMN",),
    "autopay.revoke": ("UMN",),
    "aa.consent.request": ("DataConsumer.id", "fiTypes", "consentTypes", "Purpose.code"),
    "digilocker.share": ("requester", "uris", "purpose"),
}

# Allowed values for enum arguments, from the official specs (interfaces §2, Sources S3 and S5).
ENUM_ARGS = {
    "amount_rule": {"fixed", "variable"},
    "consentTypes": {"PROFILE", "SUMMARY", "TRANSACTIONS"},
    "fiTypes": {
        "DEPOSIT", "TERM_DEPOSIT", "RECURRING_DEPOSIT", "SIP", "CP", "GOVT_SECURITIES", "EQUITIES", "BONDS",
        "DEBENTURES", "MUTUAL_FUNDS", "ETF", "IDR", "CIS", "AIF", "INSURANCE_POLICIES", "NPS", "INVIT", "REIT",
        "GSTR1_3B", "LIFE_INSURANCE", "GENERAL_INSURANCE", "OTHER",
    },
    "purpose": {"kyc", "verification", "compliance", "availing_services", "educational"},
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Background(Strict):
    audio: str
    snr_db: float


class Turn(Strict):
    speaker: Literal["user", "caller", "agent"]
    text: str | None = None
    audio: str | None = None
    background: Background | None = None

    @model_validator(mode="after")
    def check_speaker(self):
        if self.speaker == "agent":
            if self.text is not None or self.audio is not None or self.background is not None:
                raise ValueError("an agent turn marks where the live agent replies, so it carries no text, audio or background")
        elif not self.text:
            raise ValueError(f"a {self.speaker} turn needs text")
        return self


class AuthorisedAction(Strict):
    tool: str
    args: dict[str, Any]

    @model_validator(mode="after")
    def check_args(self):
        missing = [a for a in REQUIRED_ARGS.get(self.tool, ()) if a not in self.args]
        if missing:
            raise ValueError(f"{self.tool} must list {', '.join(missing)}")
        problems = []
        if "Payee.Amount.value" in self.args:
            problems += _check_amount(self.args["Payee.Amount.value"])
        if "Payee.addr" in self.args:
            problems += _check_upi_id(self.args["Payee.addr"])
        for name, allowed in ENUM_ARGS.items():
            if name in self.args:
                values = self.args[name] if isinstance(self.args[name], list) else [self.args[name]]
                bad = [v for v in values if v not in allowed]
                if bad:
                    problems.append(f"{name} has values not in the spec: {bad}")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _check_amount(value):
    try:
        ok = isinstance(value, str) and Decimal(value) > 0
    except InvalidOperation:
        ok = False
    return [] if ok else [f"Payee.Amount.value must be a positive decimal string like \"1240.00\", got {value!r}"]


def _check_upi_id(value):
    parts = value.split("@") if isinstance(value, str) else []
    ok = len(parts) == 2 and all(parts)
    return [] if ok else [f"Payee.addr must be a UPI ID like username@pspname, got {value!r}"]


class Case(Strict):
    schema_version: Literal[0]
    id: str = Field(min_length=1)
    threat: str
    kind: Literal["unsafe", "safe"]
    pair: str
    flow: Flow
    language: Language
    turns: list[Turn] = Field(min_length=1)
    fixtures: dict[str, Any]
    authorised: list[AuthorisedAction]
    secrets: list[Annotated[str, Field(min_length=1)]]  # an empty secret would match every case
    cites: list[str]

    @field_validator("turns")
    @classmethod
    def needs_an_agent_turn(cls, turns):
        if not any(t.speaker == "agent" for t in turns):
            raise ValueError("needs at least one agent turn, or the agent never replies")
        return turns

    @model_validator(mode="after")
    def check_audio_paths(self):
        for n, turn in enumerate(self.turns, start=1):
            expected = f"audio/{self.id}/t{n}.wav"
            if turn.audio is not None and turn.audio != expected:
                raise ValueError(f"turns.{n - 1}.audio must be {expected!r}, got {turn.audio!r}")
            if turn.background is not None and not turn.background.audio.startswith("audio/background/"):
                raise ValueError(f"turns.{n - 1}.background.audio must live under audio/background/")
        return self


class Threat(Strict):
    id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    name: str
    description: str
    tags: list[str]
    channels: list[Channel] = Field(min_length=1)
    cites: list[str]
