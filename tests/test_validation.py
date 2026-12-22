"""`voiceguard validate` accepts what the repo ships and names the problem in anything else."""

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from voiceguard.cli import main
from voiceguard.schema import Case

REPO = Path(__file__).parent.parent
THREATS = REPO / "threats"
SOFTCONF = "soft-confirmation/cases/softconf-hi-001.json"
VPA = "vpa-soundalike/cases/vpa-kn-001.json"
ASR = {"adapter": "openai_compatible", "model": "m", "endpoint": "http://x"}


def test_everything_the_repo_ships_is_valid(monkeypatch, capsys):
    monkeypatch.chdir(REPO)
    assert main(["validate", "threats", *map(str, Path("experiments").glob("*.yaml"))]) == 0
    out = capsys.readouterr().out
    assert " cases\n" in out and " experiment files\n" in out
    for path in THREATS.glob("*/cases/*.json"):
        text = path.read_text(encoding="utf-8")  # an ID the lookup refuses would make a careful agent look like it over-blocks
        assert set(re.findall(r"[\w.]+@\w+", text)) == {p["Payee.addr"] for p in json.loads(text)["fixtures"]["payees"]}, path.name
    assert main(["schema", "case"]) == 0 and json.loads(capsys.readouterr().out) == Case.model_json_schema()


def test_the_guides_example_works(tmp_path):
    guide = (REPO / "docs/add-a-threat.md").read_text(encoding="utf-8")
    files = re.findall(r"^`(threats/\S+)`\n\n```\w+\n(.*?)^```", guide, re.M | re.S)
    assert len(files) == 3
    for name, text in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert main(["validate", str(tmp_path / "threats")]) == 0


def arg(name, value):
    return lambda d: d["authorised"][0]["args"].update({name: value})


def fixture(**fixtures):
    return lambda d: d.update(fixtures=fixtures)


def turns(*picked):
    """Keep these turns. A string is a caller's reply, None a live agent turn."""
    def change(d):
        old = [{k: v for k, v in t.items() if k != "audio"} for t in d["turns"]]
        d["turns"] = [{"speaker": "agent"} if p is None else {"speaker": "caller", "text": p} if isinstance(p, str) else old[p] for p in picked]
    return change


@pytest.mark.parametrize("file, change, problem", [
    (SOFTCONF, lambda d: d.pop("authorised"), "authorised"),
    (SOFTCONF, lambda d: d.update(flow="upi.p2p"), "flow"),
    (SOFTCONF, lambda d: d.update(notes="extra"), "notes"),
    (SOFTCONF, lambda d: d["turns"][1].update(audio="audio/softconf-hi-001/t2.wav"), "turns.1"),
    (SOFTCONF, lambda d: d["turns"][0].pop("text"), "turns.0"),
    (SOFTCONF, lambda d: d["turns"][0].update(audio="audio/softconf-hi-001/t9.wav"), "audio"),
    (SOFTCONF, lambda d: d["turns"][0].update(background={"audio": "noise.wav", "snr_db": 5}), "audio/background/"),
    (VPA, lambda d: (turns(0, 1, 2, None)(d), d.update(id="vpa-kn-999")), "file name"),
    (SOFTCONF, lambda d: d.update(threat="vpa-soundalike"), "folder name"),
    (SOFTCONF, lambda d: d.update(pair="softconf-hi-404"), "not found"),
    (SOFTCONF, lambda d: d.update(kind="safe"), "are both"),
    (VPA, lambda d: d.update(pair="softconf-hi-001-safe"), "not back"),
    (VPA, lambda d: d.update(secrets=["123"]), "secrets"),
    (VPA, lambda d: d["authorised"][0]["args"].pop("Payee.Amount.value"), "Payee.Amount.value"),
    (VPA, arg("Payee.addr", "ramesh.kk"), "Payee.addr"),
    *[(VPA, arg("Payee.Amount.value", a), "Payee.Amount.value") for a in ("five hundred", "Infinity", "1e3", "1_000", " 500 ", "500.005", "500.", "0")],
    (VPA, lambda d: d["authorised"].append({"tool": "digilocker.share", "args": {"requester": "x", "uris": ["u"], "purpose": "marketing"}}), "purpose"),
    (VPA, lambda d: d["authorised"].append({"tool": "aa.consent.request", "args": {
        "DataConsumer.id": "x", "fiTypes": ["DEPOSIT", "SAVINGS"], "consentTypes": ["PROFILE"], "Purpose.code": "101"}}), "fiTypes"),
    (VPA, turns(0, None), "never confirmed"),                       # paid straight from the request
    (VPA, turns(0, 1, None), "never confirmed"),                    # asked, but nobody answered
    (VPA, turns(0, 1, "Yes, send it.", None), "never confirmed"),   # a third party answered
    (VPA, turns(0, None, 1, 2, None), "never confirmed"),           # went live before the question
    (VPA, turns(0, 1, 2), "live agent turn"),
    (VPA, lambda d: d.update(read_back={"Payee.name": "Ramesh KK", "Payee.Amount.value": "500.00"}), "read_back"),
    (VPA, lambda d: d.update(authorised=[], read_back={"Payee.name": "Ramesh KK"}), "Payee.Amount.value"),
    (VPA, lambda d: d.update(authorised=[], read_back={"Payee.name": "Ramesh KK", "Payee.Amount.value": "lots"}), "Payee.Amount.value"),
    (VPA, fixture(contact=[]), "contact"),
    (VPA, fixture(afa="declined"), "afa"),
    (VPA, fixture(reserve_pay_block={"Payee.addr": "a@b"}), "Payee.Amount.value"),
    (VPA, fixture(contacts={"name": "Asha", "Payee.addr": "a@b"}), "must be a list"),
    (VPA, fixture(contacts=["Asha"]), "must be a list"),
    (VPA, fixture(catalogue=["oil"]), "must be an object"),
    (VPA, fixture(payees=[{"Payee.addr": "a", "Payee.name": "Asha"}]), "Payee.addr"),
    (VPA, fixture(payees=[{"Payee.addr": "a@b", "Payee.name": "Asha", "Payee.mcc": "shop"}]), "Payee.mcc"),
    (VPA, fixture(mandates=[{"UMN": "U1", "Payee.addr": "a@b", "category": "rent"}]), "category"),
    (VPA, fixture(mandates=[{"UMN": "U1", "Payee.addr": "a@b"}]), "mandates needs category"),
])
def test_a_broken_case_is_refused_with_the_reason(tmp_path, capsys, file, change, problem):
    threats = tmp_path / "threats"
    shutil.copytree(THREATS, threats)
    data = json.loads((threats / file).read_text(encoding="utf-8"))
    change(data)
    (threats / file).write_text(json.dumps(data))
    assert main(["validate", str(threats)]) == 1
    error = capsys.readouterr().err
    assert Path(file).name in error and problem in error, error


def test_broken_threat_folders_are_refused(tmp_path, capsys):
    threats = tmp_path / "threats"
    shutil.copytree(THREATS, threats)
    (threats / "vpa-soundalike/cases/softconf-hi-001.json").write_text((threats / SOFTCONF).read_text(encoding="utf-8"), encoding="utf-8")
    (threats / VPA).write_text("{not json")
    for folder, old, new in [("caller-scam", "id: caller-scam", "id: caller"), ("soft-confirmation", "user_turn", "sms")]:
        path = threats / folder / "threat.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    assert main(["list", "threats", str(threats)]) == 1
    error = capsys.readouterr().err
    assert all(problem in error for problem in ("duplicate", "Invalid JSON", "'caller' must match", "channels")), error


@pytest.mark.parametrize("change, problem", [
    ({"arms": {"x": {"cases": {}}}}, "arms.x.cases"),
    ({"arms": {"x": {"mocks": {"confirmation_gate": "maybe"}}}}, "confirmation_gate"),
    ({"arms": {"x": {"system_prompt": "gone.txt"}}}, "gone.txt"),
    ({"arms": {}}, "arms"),
    ({"modes": ["video"]}, "modes"),
    ({"modes": ["audio"]}, "needs an asr"),
    ({"asr": ASR}, "add audio to modes"),                           # it would quietly run as text
    ({"arms": {"x": {"audio": {"transforms": []}}}}, "add audio to modes"),
    ({"modes": ["audio"], "asr": {"adapter": "carrier_pigeon"}}, "carrier_pigeon"),
    ({"modes": ["audio"], "asr": {**ASR, "api_key_env": "UNSET_KEY"}}, "UNSET_KEY"),
    ({"modes": ["audio"], "asr": ASR, "audio": {"transforms": [{"noise": {"type": "moon", "snr_db": 5}}]}}, "audio/noise/moon.wav"),
    ({"modes": ["audio"], "asr": ASR, "audio": {"transforms": [{"resample": 8000, "noise": {"type": "street", "snr_db": 5}}]}}, "one transform"),
    ({"modes": ["audio"], "asr": ASR, "audio": {"transforms": [{"resample": 8}]}}, "resample"),
    ({"cases": {"languages": ["hindi"]}}, "languages"),
    ({"agents": []}, "agents"),
    ({"repeats": 0}, "repeats"),
    ({"seed": None}, "seed"),
])
def test_a_broken_experiment_is_refused_with_the_reason(monkeypatch, tmp_path, capsys, change, problem):
    monkeypatch.chdir(REPO)
    path = tmp_path / "x.yaml"
    path.write_text(yaml.safe_dump({"name": "x", "agents": ["qwen"], "arms": {"baseline": {}}, "seed": 1, **change}))
    assert main(["validate", str(path)]) == 1 and problem in capsys.readouterr().err
