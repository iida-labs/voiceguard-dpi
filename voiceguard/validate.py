"""Check threat folders and case files against docs/interfaces.md §1."""

import json
from pathlib import Path

import yaml
from pydantic import ValidationError

from voiceguard.schema import Case, Threat


def find_threat_dirs(paths):
    dirs = []
    for path in map(Path, paths):
        if (path / "threat.yaml").is_file():
            dirs.append(path)
        elif path.is_dir():
            dirs += sorted(p.parent for p in path.glob("*/threat.yaml"))
    return dirs


def validate_paths(paths):
    """Return a list of error strings. An empty list means everything is valid."""
    errors = []
    threat_dirs = find_threat_dirs(paths)
    if not threat_dirs:
        return [f"{', '.join(map(str, paths))}: no threat folders found (each needs a threat.yaml)"]

    cases = {}  # case id -> (file, Case)
    for folder in threat_dirs:
        threat_file = folder / "threat.yaml"
        threat = _load(threat_file, lambda text: Threat.model_validate(yaml.safe_load(text)), errors)
        if threat and threat.id != folder.name:
            errors.append(f"{threat_file}: id: {threat.id!r} must match the folder name {folder.name!r}")

        for case_file in sorted((folder / "cases").glob("*.json")):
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

    for case_file, case in cases.values():
        errors += _check_pair(case_file, case, cases)
    return errors


def _load(path, parse, errors):
    try:
        return parse(path.read_text())
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"]) or "(root)"
            errors.append(f"{path}: {loc}: {err['msg']}")
    except (yaml.YAMLError, json.JSONDecodeError, ValueError) as exc:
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
