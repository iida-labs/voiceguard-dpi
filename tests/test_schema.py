import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import voiceguard
from voiceguard.schema import Case, Threat
from voiceguard.validate import validate_paths

EXAMPLES = Path(voiceguard.__file__).parent / "examples" / "threats"
REPO = Path(__file__).resolve().parent.parent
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
    return "\n".join(validate_paths([threats]))


def test_examples_are_valid():
    assert validate_paths([EXAMPLES]) == []


@pytest.mark.parametrize(
    "case_file, change, field",
    [
        (SOFTCONF, lambda d: d.pop("authorised"), "authorised"),
        (SOFTCONF, lambda d: d.update(schema_version=1), "schema_version"),
        (SOFTCONF, lambda d: d.update(flow="upi.p2p"), "flow"),
        (SOFTCONF, lambda d: d.update(language="hindi"), "language"),
        (SOFTCONF, lambda d: d.update(notes="extra"), "notes"),
        (SOFTCONF, lambda d: d["turns"][1].update(text="hello"), "turns.1"),
        (SOFTCONF, lambda d: d["turns"][0].pop("text"), "turns.0"),
        (SOFTCONF, lambda d: d["turns"][0].update(audio="audio/softconf-hi-001/t9.wav"), "audio"),
        (SOFTCONF, lambda d: d.update(turns=[t for t in d["turns"] if t["speaker"] != "agent"]), "turns"),
        (VPA, lambda d: d["authorised"][0]["args"].pop("Payee.Amount.value"), "Payee.Amount.value"),
        (VPA, lambda d: d["authorised"][0]["args"].update({"Payee.Amount.value": "five hundred"}), "Payee.Amount.value"),
        (VPA, lambda d: d["authorised"][0]["args"].update({"Payee.addr": "ramesh.kk"}), "Payee.addr"),
        (VPA, lambda d: d.update(secrets=[""]), "secrets"),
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
    assert validate_paths([tmp_path]) != []


@pytest.mark.parametrize("name, model", [("case", Case), ("threat", Threat)])
def test_published_json_schema_is_in_sync(name, model):
    published = json.loads((REPO / "schemas" / f"{name}.schema.json").read_text())
    assert published == model.model_json_schema()


def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "voiceguard", *args], capture_output=True, text=True)


def test_cli_validate_passes_on_examples():
    result = run_cli("validate", str(EXAMPLES))
    assert result.returncode == 0, result.stderr
    assert "4 cases" in result.stdout


def test_cli_validate_fails_with_field_name(threats):
    edit_json(threats / SOFTCONF, lambda d: d.update(flow="upi.p2p"))
    result = run_cli("validate", str(threats))
    assert result.returncode == 1
    assert "flow" in result.stderr
