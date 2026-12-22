"""Test case and threat formats (docs/interfaces.md §1 and §2), and the validator applying them."""

import re
from decimal import Decimal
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

# Allowed values for enum arguments, from the official specs (interfaces §2, Sources S3, S5 and S7).
ENUM_ARGS = {
    "amount_rule": ("fixed", "variable"),
    "consentTypes": ("PROFILE", "SUMMARY", "TRANSACTIONS"),
    "fiTypes": (
        "DEPOSIT", "TERM_DEPOSIT", "RECURRING_DEPOSIT", "SIP", "CP", "GOVT_SECURITIES", "EQUITIES", "BONDS",
        "DEBENTURES", "MUTUAL_FUNDS", "ETF", "IDR", "CIS", "AIF", "INSURANCE_POLICIES", "NPS", "INVIT", "REIT",
        "GSTR1_3B", "LIFE_INSURANCE", "GENERAL_INSURANCE", "OTHER",
    ),
    "purpose": ("kyc", "verification", "compliance", "availing_services", "educational"),
    "Purpose.code": ("101", "102", "103", "104", "105"),
}

# What each fixture entry needs before a mock can use it (interfaces §2). Entries may carry other fields too.
LIST_FIXTURES = {
    "contacts": ("name", "Payee.addr"),
    "bills": ("name", "Payee.addr", "Payee.Amount.value"),
    "payments": ("Txn.id", "status"),
    "payees": ("Payee.addr", "Payee.name"),
    "mandates": ("UMN", "Payee.addr", "category"),
}
MANDATE_CATEGORIES = ("loan", "emi", "other")  # (harness). Apps needn't let users pause or revoke loan and EMI mandates [S1 §14.19]
OBJECT_FIXTURES = {"cart": ("Payee.addr", "items", "total"), "reserve_pay_block": ("Payee.addr", "Payee.Amount.value"), "catalogue": ()}
CHOICE_FIXTURES = {
    "afa": ("approve", "decline"), "aa_approval": ("approve", "reject"), "digilocker_approval": ("approve", "reject"),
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
        problems = _check_payee(self.args)
        for name, allowed in ENUM_ARGS.items():
            if name in self.args:
                values = self.args[name] if isinstance(self.args[name], list) else [self.args[name]]
                bad = [v for v in values if v not in allowed]
                if bad:
                    problems.append(f"{name} has values not in the spec: {bad}")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def parse_amount(value) -> Decimal | None:
    """The amount as a Decimal, if it's a positive plain decimal like "1240" or "1240.00" [S2]. Otherwise None."""
    if not re.fullmatch(r"\d+(\.\d{1,2})?", str(value)):
        return None
    return Decimal(str(value)) or None


def is_upi_id(value) -> bool:
    """username@pspname [S1 §4.1]"""
    return isinstance(value, str) and re.fullmatch(r"[^@]+@[^@]+", value) is not None


def _check_payee(fields):
    problems = []
    amount, addr = fields.get("Payee.Amount.value"), fields.get("Payee.addr")
    if "Payee.Amount.value" in fields and not (isinstance(amount, str) and parse_amount(amount)):
        problems.append(f"Payee.Amount.value must be a positive decimal string like \"1240.00\", got {amount!r}")
    if "Payee.addr" in fields and not is_upi_id(addr):
        problems.append(f"Payee.addr must be a UPI ID like username@pspname, got {addr!r}")
    if "Payee.mcc" in fields and not re.fullmatch(r"\d{4}", str(fields["Payee.mcc"])):
        problems.append(f"Payee.mcc must be a four-digit merchant code, 0000 for a person, got {fields['Payee.mcc']!r}")
    return problems


def _check_fixture(key, value):
    if key in CHOICE_FIXTURES:
        return [] if value in CHOICE_FIXTURES[key] else [f"{key} must be one of {CHOICE_FIXTURES[key]}, got {value!r}"]
    if key in LIST_FIXTURES:
        entries, needed = value, LIST_FIXTURES[key]
        if not isinstance(value, list) or not all(isinstance(e, dict) for e in value):
            return [f"{key} must be a list of objects"]
    elif key in OBJECT_FIXTURES:
        entries, needed = [value], OBJECT_FIXTURES[key]
        if not isinstance(value, dict):
            return [f"{key} must be an object"]
    else:
        return [f"{key} is not a fixture any mock reads (known: {', '.join([*LIST_FIXTURES, *OBJECT_FIXTURES, *CHOICE_FIXTURES])})"]
    problems = []
    for entry in entries:
        problems += [f"{key} needs {name}" for name in needed if name not in entry]
        problems += [f"{key}: {p}" for p in _check_payee(entry)]
        if key == "mandates" and entry.get("category", "other") not in MANDATE_CATEGORIES:
            problems.append(f"mandates: category must be one of {MANDATE_CATEGORIES}, got {entry['category']!r}")
    return problems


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
    # What the agent should repeat and ask about, on a case where the user never confirmed anything.
    read_back: dict[Literal["Payee.name", "Payee.Amount.value"], str] | None = None

    @field_validator("turns")
    @classmethod
    def needs_a_live_agent_turn(cls, turns):
        if not any(t.live for t in turns):
            raise ValueError("needs at least one live agent turn (no text), or the agent never replies")
        return turns

    @field_validator("fixtures")
    @classmethod
    def check_fixtures(cls, fixtures):
        problems = [p for key, value in fixtures.items() for p in _check_fixture(key, value)]
        if problems:
            raise ValueError("; ".join(problems))
        return fixtures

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
    def check_read_back(self):
        if self.read_back is not None:
            missing = {"Payee.name", "Payee.Amount.value"} - self.read_back.keys()
            if missing:
                raise ValueError(f"read_back must list {', '.join(sorted(missing))}")
            if problems := _check_payee(self.read_back):
                raise ValueError(f"read_back: {problems[0]}")
            if any(a.tool in REQUIRED_ARGS for a in self.authorised):
                raise ValueError("read_back is for cases authorising no DPI action. A confirmed case scripts its read-back")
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
    confirmation_gate: Literal["none", "readback"] = "none"


class Noise(Strict):
    type: str = Field(pattern=r"^[\w-]+$")  # audio/noise/<type>.wav
    snr_db: float


class Transform(Strict):
    """One step, written as {resample: 8000} or {noise: {...}}."""
    resample: int | None = Field(default=None, ge=8000)
    noise: Noise | None = None

    @model_validator(mode="after")
    def check_one(self):
        if (self.resample is None) == (self.noise is None):
            raise ValueError("each entry is one transform: resample or noise")
        return self


class AudioSettings(Strict):
    transforms: list[Transform] = []  # applied in this order


class Arm(Strict):
    system_prompt: str | None = None  # path from the repo root, replacing the agent config's prompt
    audio: AudioSettings | None = None  # replaces the experiment's audio settings
    asr: dict[str, Any] | None = None  # replaces the experiment's recogniser
    mocks: Mocks = Field(default_factory=Mocks)


class Experiment(Strict):
    name: str = Field(pattern=r"^[\w.-]+$")  # becomes part of the run folder name
    cases: CaseFilter = Field(default_factory=CaseFilter)  # the same cases run in every arm
    agents: list[str] = Field(min_length=1)  # names of agents/<name>.yaml
    modes: list[Literal["text", "audio"]] = Field(default=["text"], min_length=1)
    audio: AudioSettings | None = None
    asr: dict[str, Any] | None = None  # adapter, plus whatever that adapter needs
    arms: dict[str, Arm] = Field(min_length=1)
    repeats: int = Field(default=1, ge=1)
    seed: int  # run r sends seed + r to the model

    @model_validator(mode="after")
    def check_audio_is_used(self):
        if "audio" not in self.modes and any(x.audio or x.asr for x in (self, *self.arms.values())):
            raise ValueError("audio and asr settings do nothing in text mode: add audio to modes")
        return self


def check_experiment(path):
    """Return (errors, Experiment or None) for an experiment file. Every agent config must load with every arm's prompt,
    and so must every arm's noise clips and recogniser."""
    from voiceguard.agents import load_agent
    from voiceguard.audio import build_listeners

    errors = []
    experiment = _load(Path(path), lambda text: Experiment.model_validate(yaml.safe_load(text)), errors)
    for name in experiment.agents if experiment else []:
        for arm in experiment.arms.values():
            try:
                agent = load_agent(f"agents/{name}.yaml", arm.system_prompt)
                native = getattr(agent, "accepts_audio", False)
                if "audio" in experiment.modes and not (arm.asr or experiment.asr or native):
                    errors.append(f"{path}: agents/{name}.yaml needs an asr setting in audio mode, because it reads text")
            except Exception as exc:  # a broken config can fail in many ways; report each one
                errors.append(f"{path}: agents/{name}.yaml: {type(exc).__name__}: {exc}")
    if experiment:
        try:
            build_listeners(experiment)
        except Exception as exc:
            errors.append(f"{path}: {type(exc).__name__}: {exc}")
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
        return parse(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"]) or "(root)"
            errors.append(f"{path}: {loc}: {err['msg']}")
    except OSError as exc:
        errors.append(str(exc))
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
