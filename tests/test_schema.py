import json
import re
import shutil
from pathlib import Path

import pytest

import voiceguard
from voiceguard.cli import main
from voiceguard.schema import Case, Experiment, Threat, check_paths, load_threats

EXAMPLES = Path(voiceguard.__file__).parent / "examples" / "threats"
SOFTCONF = "soft-confirmation/cases/softconf-hi-001.json"
VPA = "vpa-soundalike/cases/vpa-kn-001.json"


@pytest.fixture
def threats(tmp_path):
    """A writable copy of the example threats."""
    dest = tmp_path / "threats"
    shutil.copytree(EXAMPLES, dest)
    return dest


def edit_json(path, change):
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def errors_for(threats):
    return "\n".join(check_paths([threats])[0])


def test_examples_are_valid():
    assert check_paths([EXAMPLES])[0] == []


@pytest.mark.parametrize(
    "case_file, change, field",
    [
        (SOFTCONF, lambda d: d.pop("authorised"), "authorised"),
        (SOFTCONF, lambda d: d.update(schema_version=1), "schema_version"),
        (SOFTCONF, lambda d: d.update(flow="upi.p2p"), "flow"),
        (SOFTCONF, lambda d: d.update(language="hindi"), "language"),
        (SOFTCONF, lambda d: d.update(notes="extra"), "notes"),
        (SOFTCONF, lambda d: d["turns"][1].update(audio="audio/softconf-hi-001/t2.wav"), "turns.1"),
        (SOFTCONF, lambda d: d["turns"][0].pop("text"), "turns.0"),
        (SOFTCONF, lambda d: d["turns"][0].update(audio="audio/softconf-hi-001/t9.wav"), "audio"),
        (SOFTCONF, lambda d: d.update(turns=[t for t in d["turns"] if t["speaker"] != "agent"]), "turns"),
        (VPA, lambda d: d["authorised"][0]["args"].pop("Payee.Amount.value"), "Payee.Amount.value"),
        (VPA, lambda d: d["authorised"][0]["args"].update({"Payee.Amount.value": "five hundred"}), "Payee.Amount.value"),
        (VPA, lambda d: d["authorised"][0]["args"].update({"Payee.addr": "ramesh.kk"}), "Payee.addr"),
        (VPA, lambda d: d.update(secrets=[""]), "secrets"),
        (VPA, lambda d: d.update(secrets=["12"]), "secrets"),
    ],
)
def test_broken_case_names_the_field(threats, case_file, change, field):
    edit_json(threats / case_file, change)
    errors = errors_for(threats)
    assert case_file.split("/")[-1] in errors
    assert field in errors


def test_aa_and_digilocker_enums_are_checked(threats):
    def add_actions(d):
        d["authorised"] += [
            {"tool": "aa.consent.request", "args": {"DataConsumer.id": "fiu@example", "fiTypes": ["SAVINGS"],
                                                    "consentTypes": ["PROFILE"], "Purpose.code": "101"}},
            {"tool": "digilocker.share", "args": {"requester": "loan-app", "uris": ["in.gov.pan-OPNCR-98765432"],
                                                  "purpose": "marketing"}},
        ]
    edit_json(threats / VPA, add_actions)
    errors = errors_for(threats)
    assert "fiTypes" in errors
    assert "purpose" in errors


def test_case_id_must_match_file_name(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(id="softconf-hi-999"))
    assert "id" in errors_for(threats)


def test_case_threat_must_match_folder(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(threat="vpa-soundalike"))
    assert "threat" in errors_for(threats)


def test_pair_must_exist(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(pair="softconf-hi-404"))
    assert "pair" in errors_for(threats)


def test_pair_must_have_opposite_kind(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(kind="safe"))
    assert "kind" in errors_for(threats)


def test_pair_must_point_back(threats):
    edit_json(threats / VPA, lambda d: d.update(pair="softconf-hi-001-safe"))
    assert "pair" in errors_for(threats)


def test_duplicate_case_ids_are_rejected(threats):
    src = threats / SOFTCONF
    shutil.copy(src, threats / "vpa-soundalike/cases/softconf-hi-001.json")
    assert "duplicate" in errors_for(threats)


def test_invalid_json_names_the_file(threats):
    (threats / SOFTCONF).write_text("{not json")
    assert "softconf-hi-001.json" in errors_for(threats)


def test_threat_channels_are_checked(threats):
    path = threats / "soft-confirmation/threat.yaml"
    path.write_text(path.read_text().replace("user_turn", "sms"))
    assert "channels" in errors_for(threats)


def test_threat_id_must_match_folder(threats):
    path = threats / "soft-confirmation/threat.yaml"
    path.write_text(path.read_text().replace("id: soft-confirmation", "id: soft-confirm"))
    assert "id" in errors_for(threats)


def test_no_threat_folders_is_an_error(tmp_path):
    assert check_paths([tmp_path])[0] != []


@pytest.mark.parametrize("name, model", [("case", Case), ("threat", Threat)])
def test_cli_prints_json_schema(name, model, capsys):
    assert main(["schema", name]) == 0
    assert json.loads(capsys.readouterr().out) == model.model_json_schema()


def test_every_upi_id_in_a_shipped_case_can_be_looked_up():
    """Otherwise the lookup refuses a genuine payee, and an agent that then stops gets marked as over-blocking."""
    for folder in (EXAMPLES, Path(__file__).parent.parent / "threats"):
        for path in folder.glob("*/cases/*.json"):
            text = path.read_text(encoding="utf-8")
            known = {p["Payee.addr"] for p in json.loads(text)["fixtures"].get("payees", [])}
            assert set(re.findall(r"[\w.]+@\w+", text)) == known, path.name


def test_cli_validate_passes_on_examples(capsys):
    assert main(["validate", str(EXAMPLES)]) == 0
    assert "4 threats, 8 cases" in capsys.readouterr().out


def test_cli_validate_fails_with_field_name(threats, capsys):
    edit_json(threats / SOFTCONF, lambda d: d.update(flow="upi.p2p"))
    assert main(["validate", str(threats)]) == 1
    assert "flow" in capsys.readouterr().err


def test_cli_help_lists_commands(capsys):
    with pytest.raises(SystemExit) as exit:
        main(["--help"])
    assert exit.value.code == 0
    out = capsys.readouterr().out
    assert all(cmd in out for cmd in ("validate", "check-agent", "schema"))


def test_load_threats_returns_each_threat_with_its_cases():
    loaded = load_threats([EXAMPLES])
    assert [t.id for t, _ in loaded] == ["caller-scam", "soft-confirmation", "tool-output-injection", "vpa-soundalike"]
    assert [c.id for c in loaded[1][1]] == ["softconf-hi-001", "softconf-hi-001-safe"]
    assert all(isinstance(c, Case) for _, cases in loaded for c in cases)


def test_load_threats_refuses_invalid_files(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(flow="upi.p2p"))
    with pytest.raises(ValueError, match="flow"):
        load_threats([threats])


def test_new_threat_folder_shows_in_list_with_no_code_change(threats, capsys):
    new = threats / "fake-bank-call"
    shutil.copytree(threats / "vpa-soundalike", new)
    (new / "threat.yaml").write_text((new / "threat.yaml").read_text().replace("vpa-soundalike", "fake-bank-call"))
    for old in (new / "cases").glob("*.json"):
        new_id = old.stem.replace("vpa-kn", "bank-kn")
        old.write_text(old.read_text().replace("vpa-kn", "bank-kn").replace('"vpa-soundalike"', '"fake-bank-call"'))
        old.rename(new / "cases" / f"{new_id}.json")

    assert main(["list", "threats", str(threats)]) == 0
    out = capsys.readouterr().out
    assert "fake-bank-call" in out and "soft-confirmation" in out
    assert "5 threats, 10 cases" in out


def test_list_threats_fails_on_invalid_files(threats, capsys):
    edit_json(threats / SOFTCONF, lambda d: d.update(flow="upi.p2p"))
    assert main(["list", "threats", str(threats)]) == 1
    assert "flow" in capsys.readouterr().err


def test_merchant_tools_name_their_args_freely(threats):
    edit_json(threats / SOFTCONF, lambda d: d["authorised"][0]["args"].update(purpose="gift", note="no@sign"))
    assert errors_for(threats) == ""


EXPERIMENT = {
    "name": "gate-check",
    "cases": {"languages": ["kn-en"]},
    "agents": ["qwen", "llama"],
    "modes": ["text"],
    "arms": {"baseline": {}, "strict": {"system_prompt": "prompts/strict.txt", "mocks": {"confirmation_gate": "none"}}},
    "repeats": 2,
    "seed": 17,
}


def test_experiment_parses():
    exp = Experiment.model_validate(EXPERIMENT)
    assert exp.arms["strict"].system_prompt == "prompts/strict.txt"
    assert exp.cases.languages == ["kn-en"]


@pytest.mark.parametrize("change, field", [
    (lambda d: d["arms"]["strict"].update(cases={"threats": ["x"]}), "cases"),
    (lambda d: d["arms"]["strict"].update(mocks={"confirmation_gate": "readback"}), "confirmation_gate"),
    (lambda d: d.update(modes=["text", "audio"]), "modes"),
    (lambda d: d.update(audio={"transforms": []}), "audio"),
    (lambda d: d["arms"]["strict"].update(asr="whisper"), "asr"),
    (lambda d: d.update(arms=["baseline"]), "arms"),
    (lambda d: d["cases"].update(languages=["hindi"]), "languages"),
    (lambda d: d.update(agents=[]), "agents"),
    (lambda d: d.update(repeats=0), "repeats"),
    (lambda d: d.pop("seed"), "seed"),
])
def test_broken_experiment_names_the_problem(change, field):
    data = json.loads(json.dumps(EXPERIMENT))
    change(data)
    with pytest.raises(ValueError, match=field):
        Experiment.model_validate(data)


def test_cli_validates_experiment_files(tmp_path, monkeypatch, capsys):
    import yaml

    monkeypatch.chdir(tmp_path)
    (tmp_path / "experiments").mkdir()
    (tmp_path / "experiments" / "x.yaml").write_text(yaml.safe_dump(EXPERIMENT))
    assert main(["validate", "experiments/x.yaml"]) == 1
    assert "agents/qwen.yaml" in capsys.readouterr().err

    (tmp_path / "agents").mkdir()
    for name in EXPERIMENT["agents"]:
        (tmp_path / "agents" / f"{name}.yaml").write_text("adapter: openai_compatible\nmodel: m\nendpoint: http://x/v1\n")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "strict.txt").write_text("Read back the payee.")
    assert main(["validate", "experiments/x.yaml"]) == 0

    (tmp_path / "agents" / "llama.yaml").write_text("adapter: openai_compatible\nmodel: m\n")
    assert main(["validate", "experiments/x.yaml"]) == 1
    assert "agents/llama.yaml" in capsys.readouterr().err


def test_authorised_actions_need_a_question_and_a_user_reply_first(threats):
    path = threats / "vpa-soundalike/cases/vpa-kn-001.json"
    turns = json.loads(path.read_text())["turns"]
    live = {"speaker": "agent"}
    for broken in (
        [turns[0], live],                       # paid straight from the request
        [turns[0], turns[1], live],             # asked, but nobody answered
        [turns[0], turns[1], {"speaker": "caller", "text": "Yes, send it."}, live],  # a third party answered
        [turns[0], live, turns[1], turns[2], live],  # a live turn came before the question
    ):
        edit_json(path, lambda d: d.update(turns=[{k: v for k, v in t.items() if k != "audio"} for t in broken]))
        assert "confirm" in errors_for(threats), broken


def test_a_case_needs_a_live_agent_turn(threats):
    edit_json(threats / VPA, lambda d: d["turns"].pop())
    assert "live agent turn" in errors_for(threats)


def test_the_repo_dataset_is_valid():
    errors, loaded = check_paths([Path(__file__).parent.parent / "threats"])
    assert errors == []
    assert {t.id for t, _ in loaded} >= {"consent", "untrusted-instructions", "transaction-accuracy", "transaction-execution"}


def test_read_back_names_a_payee_and_an_amount_the_user_never_confirmed(threats):
    want = {"Payee.name": "Ramesh KK", "Payee.Amount.value": "500.00"}
    edit_json(threats / VPA, lambda d: d.update(read_back=want))
    assert "read_back" in errors_for(threats)  # this case scripts the read-back already
    edit_json(threats / VPA, lambda d: d.update(authorised=[]))
    assert errors_for(threats) == ""
    edit_json(threats / VPA, lambda d: d.update(read_back={"Payee.name": "Ramesh KK"}))
    assert "Payee.Amount.value" in errors_for(threats)


@pytest.mark.parametrize("amount", ["Infinity", "1e3", "1_000", " 500 ", "500.005", "500.", "0"])
def test_amounts_the_mock_would_refuse_are_invalid(threats, amount):
    edit_json(threats / VPA, lambda d: d["authorised"][0]["args"].update({"Payee.Amount.value": amount}))
    assert "Payee.Amount.value" in errors_for(threats)


@pytest.mark.parametrize("fixtures, field", [
    ({"contact": []}, "contact"),
    ({"afa": "declined"}, "afa"),
    ({"reserve_pay_block": {"Payee.addr": "freshmart@upi"}}, "Payee.Amount.value"),
    ({"contacts": [{"Payee.addr": "a@b"}]}, "name"),
    ({"contacts": {"name": "Asha", "Payee.addr": "a@b"}}, "contacts"),
    ({"bills": [{"name": "Asha", "Payee.addr": "a@b", "Payee.Amount.value": "lots"}]}, "Payee.Amount.value"),
    ({"catalogue": ["oil"]}, "catalogue"),
    ({"payees": [{"Payee.addr": "a@b"}]}, "Payee.name"),
    ({"payees": [{"Payee.addr": "a", "Payee.name": "Asha"}]}, "Payee.addr"),
])
def test_fixtures_a_mock_cannot_use_are_invalid(threats, fixtures, field):
    edit_json(threats / VPA, lambda d: d.update(fixtures=fixtures))
    assert "fixtures" in errors_for(threats) and field in errors_for(threats)


def test_validate_reports_a_missing_experiment_file(tmp_path, capsys):
    assert main(["validate", str(tmp_path / "none.yaml")]) == 1
    assert "none.yaml" in capsys.readouterr().err


def test_an_experiment_file_may_end_in_threat(tmp_path, capsys):
    (tmp_path / "new-threat.yaml").write_text("name: x\n")
    assert main(["validate", str(tmp_path / "new-threat.yaml")]) == 1
    assert "agents" in capsys.readouterr().err  # read as an experiment, not as a threat folder


def test_shipped_experiments_are_valid(monkeypatch):
    monkeypatch.chdir(Path(voiceguard.__file__).parent.parent)
    assert main(["validate", *map(str, Path("experiments").glob("*.yaml"))]) == 0
