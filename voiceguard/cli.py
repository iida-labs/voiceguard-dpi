import argparse
import json
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="voiceguard", description="VoiceGuard-DPI eval harness")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="check threat folders and case files against docs/interfaces.md")
    validate.add_argument("paths", nargs="+", help="threat folders or directories holding them, and experiment files")

    list_ = sub.add_parser("list", help="list the threats the harness can see")
    list_.add_argument("what", choices=["threats"])
    list_.add_argument("paths", nargs="*", default=["threats"], help="threat folders, or directories holding them (default: threats/)")

    run = sub.add_parser("run", help="run an experiment grid, or every case against one agent, and write traces.jsonl")
    run.add_argument("experiment", nargs="?", help="experiments/<name>.yaml")
    run.add_argument("--agent", help="path to one agent config, to run instead of an experiment")
    run.add_argument("--threats", nargs="+", default=["threats"], help="threat folders, or directories holding them (default: threats/)")

    check = sub.add_parser("check-agent", help="run a tiny conformance conversation against an agent config")
    check.add_argument("config", help="path to agents/<name>.yaml")

    schema = sub.add_parser("schema", help="print the JSON Schema for case or threat files")
    schema.add_argument("kind", choices=["case", "threat"])

    args = parser.parse_args(argv)
    if args.command == "validate":
        return run_validate(args.paths)
    if args.command == "list":
        return run_list_threats(args.paths)
    if args.command == "run":
        if bool(args.experiment) == bool(args.agent):
            run.error("give either an experiment file or --agent")
        return run_run(args.experiment, args.agent, args.threats)
    if args.command == "check-agent":
        return run_check_agent(args.config)
    if args.command == "schema":
        from voiceguard.schema import Case, Threat

        model = Case if args.kind == "case" else Threat
        print(json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False))
    return 0


def run_validate(paths):
    from voiceguard.schema import check_experiment, check_paths

    experiments = [p for p in paths if p.endswith((".yaml", ".yml")) and not p.endswith("threat.yaml")]
    threat_paths = [p for p in paths if p not in experiments]
    errors, loaded = check_paths(threat_paths) if threat_paths else ([], [])
    for path in experiments:
        errors += check_experiment(path)[0]
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    if threat_paths:
        print(f"OK: {len(loaded)} threats, {sum(len(cases) for _, cases in loaded)} cases")
    if experiments:
        print(f"OK: {len(experiments)} experiment files")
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


def run_run(experiment_file, agent_config, threat_paths):
    import re
    from datetime import datetime
    from pathlib import Path

    import yaml

    from voiceguard.agents import load_agent
    from voiceguard.runner import build_agents, run_experiment, select_cases
    from voiceguard.schema import Experiment, check_experiment, load_threats

    try:
        if experiment_file:
            errors, experiment = check_experiment(experiment_file)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1

            def make_agent(name, system_prompt, seed):
                return load_agent(Path("agents") / f"{name}.yaml", system_prompt, seed)
        else:
            config = yaml.safe_load(Path(agent_config).read_text()) or {}
            name = re.sub(r"[^\w.-]+", "-", Path(agent_config).stem)
            seed = (config.get("params") or {}).get("seed", 0)  # keep the config's own seed
            experiment = Experiment(name=name, agents=[name], arms={"baseline": {}}, seed=seed)

            def make_agent(name, system_prompt, seed):
                return load_agent(agent_config, system_prompt, seed)

        cases = select_cases(experiment.cases, load_threats(threat_paths))
        if not cases:
            raise ValueError("no cases match: check the experiment's case filter and --threats")
        agents = build_agents(experiment, make_agent)  # a broken config fails here, before anything is written
    except Exception as exc:  # bad configs and threat files fail in many ways; report and stop
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    base = Path("runs") / f"{datetime.now():%Y%m%d-%H%M%S}-{experiment.name}"
    out_dir, n = base, 1
    while out_dir.exists():  # two runs started in the same second
        n += 1
        out_dir = base.with_name(f"{base.name}-{n}")
    out_dir.mkdir(parents=True)
    out = out_dir / "traces.jsonl"
    with out.open("w") as f:
        for t in run_experiment(experiment, cases, agents):
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
            f.flush()  # a crash or Ctrl-C keeps every finished run
            print(f"{t['agent']:<12} {t['arm']:<10} r{t['repeat']}  {t['case_id']:<24} {t['error'] or ', '.join(t['labels'])}")
    print(f"wrote {out}")
    return 0


def run_check_agent(config):
    from voiceguard.agents import check_agent, load_agent

    problems = check_agent(load_agent(config))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"OK: {config} conforms to the agent interface")
    return 0
