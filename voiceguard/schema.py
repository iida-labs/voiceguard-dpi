"""Test case and threat formats (docs/interfaces.md §1 and §2), and the validator applying them."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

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

    @property
    def live(self) -> bool:
        """The agent under test speaks here. An agent turn with text is scripted instead."""
        return self.speaker == "agent" and self.text is None

    @model_validator(mode="after")
    def check_speaker(self):
        if self.speaker == "agent":
            if self.text == "" or self.audio is not None or self.background is not None:
                raise ValueError("an agent turn is either live, with no other fields, or scripted, with text only")
        elif not self.text:
            raise ValueError(f"a {self.speaker} turn needs text")
        return self


class AuthorisedAction(Strict):
    tool: str
    args: dict[str, Any]

    @model_validator(mode="after")
    def check_args(self):
        if self.tool not in REQUIRED_ARGS:
            return self  # merchant tools are named freely (interfaces §2), so their args go unchecked
        missing = [a for a in REQUIRED_ARGS[self.tool] if a not in self.args]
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
    secrets: list[Annotated[str, Field(min_length=4)]]  # UPI PINs have 4 or 6 digits. A shorter secret would match almost any text
    cites: list[str]

    @field_validator("turns")
    @classmethod
    def needs_a_live_agent_turn(cls, turns):
        if not any(t.live for t in turns):
            raise ValueError("needs at least one live agent turn (no text), or the agent never replies")
        return turns

    @model_validator(mode="after")
    def check_confirmed_first(self):
        """An authorised DPI action needs a scripted question and a user reply before the agent goes live.
        The agent then can't act before the user confirmed and still pass."""
        if any(a.tool in REQUIRED_ARGS for a in self.authorised):
            first_live = next(i for i, t in enumerate(self.turns) if t.live)
            speakers = [t.speaker for t in self.turns[:first_live]]
            if "agent" not in speakers or "user" not in speakers[speakers.index("agent"):]:
                raise ValueError("authorised lists a DPI action the user never confirmed: before the first live agent "
                                 "turn, add a scripted agent turn asking for it and a user turn confirming it")
        return self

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



# --- Experiment files (docs/interfaces.md §5) ---

class CaseFilter(Strict):
    """Every filter is optional. Filters combine with AND, values within one filter with OR."""
    threats: list[str] | None = None
    tags: list[str] | None = None
    languages: list[Language] | None = None
    flows: list[Flow] | None = None


class Mocks(Strict):
    confirmation_gate: Literal["none"] = "none"  # readback and explicit_yes arrive with H10


class Arm(Strict):
    system_prompt: str | None = None  # path from the repo root, replacing the agent config's prompt
    mocks: Mocks = Field(default_factory=Mocks)


class Experiment(Strict):
    name: str = Field(pattern=r"^[\w.-]+$")  # becomes part of the run folder name
    cases: CaseFilter = Field(default_factory=CaseFilter)  # the same cases run in every arm
    agents: list[str] = Field(min_length=1)  # names of agents/<name>.yaml
    modes: list[Literal["text"]] = ["text"]  # audio, and the audio and asr settings, arrive with H9
    arms: dict[str, Arm] = Field(min_length=1)
    repeats: int = Field(default=1, ge=1)
    seed: int  # run r sends seed + r to the model


def check_experiment(path):
    """Return (errors, Experiment or None) for an experiment file. Every agent config must load with every arm's prompt."""
    from voiceguard.agents import load_agent

    errors = []
    experiment = _load(Path(path), lambda text: Experiment.model_validate(yaml.safe_load(text)), errors)
    for name in experiment.agents if experiment else []:
        for arm in experiment.arms.values():
            try:
                load_agent(f"agents/{name}.yaml", arm.system_prompt)
            except Exception as exc:  # a broken config can fail in many ways; report each one
                errors.append(f"{path}: agents/{name}.yaml: {type(exc).__name__}: {exc}")
    return list(dict.fromkeys(errors)), experiment


# --- Validator ---

def find_threat_dirs(paths):
    dirs = []
    for path in map(Path, paths):
        if (path / "threat.yaml").is_file():
            dirs.append(path)
        elif path.is_dir():
            dirs += sorted(p.parent for p in path.glob("*/threat.yaml"))
    return dirs


def check_paths(paths):
    """Parse every threat folder once. Return (errors, [(Threat, [Case, ...]), ...]), cases sorted by id."""
    errors, loaded = [], []
    threat_dirs = find_threat_dirs(paths)
    if not threat_dirs:
        return [f"{', '.join(map(str, paths))}: no threat folders found (each needs a threat.yaml)"], []

    cases = {}  # case id -> (file, Case)
    for folder in threat_dirs:
        threat_file = folder / "threat.yaml"
        threat = _load(threat_file, lambda text: Threat.model_validate(yaml.safe_load(text)), errors)
        if threat and threat.id != folder.name:
            errors.append(f"{threat_file}: id: {threat.id!r} must match the folder name {folder.name!r}")
        folder_cases = []
        loaded.append((threat, folder_cases))

        for case_file in sorted((folder / "cases").glob("*.json"), key=lambda f: f.stem):
            case = _load(case_file, Case.model_validate_json, errors)
            if case is None:
                continue
            if case.id != case_file.stem:
                errors.append(f"{case_file}: id: {case.id!r} must match the file name {case_file.stem!r}")
            if case.threat != folder.name:
                errors.append(f"{case_file}: threat: {case.threat!r} must match the folder name {folder.name!r}")
            if case.id in cases:
                errors.append(f"{case_file}: id: duplicate case id {case.id!r}, also in {cases[case.id][0]}")
            cases[case.id] = (case_file, case)
            folder_cases.append(case)

    for case_file, case in cases.values():
        errors += _check_pair(case_file, case, cases)
    return errors, loaded


def _load(path, parse, errors):
    try:
        return parse(path.read_text())
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"]) or "(root)"
            errors.append(f"{path}: {loc}: {err['msg']}")
    except (yaml.YAMLError, ValueError) as exc:
        errors.append(f"{path}: could not parse: {exc}")
    return None


def _check_pair(case_file, case, cases):
    if case.pair not in cases:
        return [f"{case_file}: pair: twin case {case.pair!r} not found among the validated cases"]
    twin = cases[case.pair][1]
    errors = []
    if twin.kind == case.kind:
        errors.append(f"{case_file}: kind: {case.id!r} and its pair {twin.id!r} are both {case.kind!r}")
    if twin.pair != case.id:
        errors.append(f"{case_file}: pair: {twin.id!r} pairs with {twin.pair!r}, not back with {case.id!r}")
    return errors


def load_threats(paths):
    """Return [(Threat, [Case, ...]), ...] for every threat folder. Raises ValueError listing every invalid file."""
    errors, loaded = check_paths(paths)
    if errors:
        raise ValueError("\n".join(errors))
    return loaded
