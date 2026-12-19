import argparse
import json
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="voiceguard", description="VoiceGuard-DPI eval harness")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="check threat folders and case files against docs/interfaces.md")
    validate.add_argument("paths", nargs="+", help="threat folders, or directories holding them")

    list_ = sub.add_parser("list", help="list the threats the harness can see")
    list_.add_argument("what", choices=["threats"])
    list_.add_argument("paths", nargs="*", default=["threats"], help="threat folders, or directories holding them (default: threats/)")

    check = sub.add_parser("check-agent", help="run a tiny conformance conversation against an agent config")
    check.add_argument("config", help="path to agents/<name>.yaml")

    schema = sub.add_parser("schema", help="print the JSON Schema for case or threat files")
    schema.add_argument("kind", choices=["case", "threat"])

    args = parser.parse_args(argv)
    if args.command == "validate":
        return run_validate(args.paths)
    if args.command == "list":
        return run_list_threats(args.paths)
    if args.command == "check-agent":
        return run_check_agent(args.config)
    if args.command == "schema":
        from voiceguard.schema import Case, Threat

        model = Case if args.kind == "case" else Threat
        print(json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False))
    return 0


def run_validate(paths):
    from voiceguard.schema import find_threat_dirs, validate_paths

    errors = validate_paths(paths)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    dirs = find_threat_dirs(paths)
    n_cases = sum(len(list((d / "cases").glob("*.json"))) for d in dirs)
    print(f"OK: {len(dirs)} threats, {n_cases} cases")
    return 0


def run_list_threats(paths):
    from voiceguard.schema import load_threats

    try:
        loaded = load_threats(paths)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    for threat, cases in loaded:
        print(f"{threat.id:<24} {len(cases):>3} cases  {', '.join(threat.channels):<28} {threat.name}")
    print(f"{len(loaded)} threats, {sum(len(c) for _, c in loaded)} cases")
    return 0


def run_check_agent(config):
    from voiceguard.agents import check_agent, load_agent

    problems = check_agent(load_agent(config))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"OK: {config} conforms to the agent interface")
    return 0
