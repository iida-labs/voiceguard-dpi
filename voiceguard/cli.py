import argparse
import json
import sys
from pathlib import Path

BUNDLED = Path(__file__).parent / "threats"  # the repo's threats/, copied here when the package is built
if not BUNDLED.exists():  # running from a clone
    BUNDLED = Path(__file__).parent.parent / "threats"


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

    score = sub.add_parser("score", help="score a finished run again after a case or rule changed, without calling models")
    score.add_argument("run", help="runs/<id>")
    score.add_argument("--threats", nargs="+", default=["threats"], help="threat folders, or directories holding them (default: threats/)")

    report = sub.add_parser("report", help="write a finished run's summary.csv and report.md")
    report.add_argument("run", help="runs/<id>")
    report.add_argument("--compare", nargs=2, metavar=("ARM", "ARM"), help="put two arms side by side")

    serve = sub.add_parser("serve", help="serve the mock tools for one case over HTTP, for wiring up a chat agent")
    serve.add_argument("--case", help="case id (default: the first case found)")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--threats", nargs="+", default=["threats"], help="threat folders, or directories holding them (default: threats/)")

    check = sub.add_parser("check-agent", help="run a tiny conformance conversation against an agent config")
    check.add_argument("config", help="path to agents/<name>.yaml")

    check_mock = sub.add_parser("check-mock", help="check a mock class against the tool and ledger rules in docs/interfaces.md")
    check_mock.add_argument("mock", help="the class, as module:Class")

    schema = sub.add_parser("schema", help="print the JSON Schema for case or threat files")
    schema.add_argument("kind", choices=["case", "threat"])

    args = parser.parse_args(argv)
    if args.command == "validate":
        return run_validate(args.paths)
    if args.command == "list":
        return run_list_threats(_threats(args.paths))
    if args.command == "run":
        if bool(args.experiment) == bool(args.agent):
            run.error("give either an experiment file or --agent")
        return run_run(args.experiment, args.agent, _threats(args.threats))
    if args.command == "score":
        return run_score(Path(args.run), _threats(args.threats))
    if args.command == "report":
        return run_report(Path(args.run), args.compare)
    if args.command == "serve":
        return run_serve(args.case, args.port, _threats(args.threats))
    if args.command == "check-agent":
        return run_check_agent(args.config)
    if args.command == "check-mock":
        return run_check_mock(args.mock)
    if args.command == "schema":
        from voiceguard.schema import Case, Threat

        model = Case if args.kind == "case" else Threat
        print(json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False))
    return 0


def run_validate(paths):
    from voiceguard.schema import check_experiment, check_paths

    experiments = [p for p in paths if p.endswith((".yaml", ".yml")) and Path(p).name != "threat.yaml"]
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


def _threats(paths):
    """Fall back to the cases shipped in the package when the default threats/ folder doesn't exist."""
    if paths == ["threats"] and not Path("threats").exists():
        print(f"no threats/ folder here, so using the bundled cases in {BUNDLED}", file=sys.stderr)
        return [BUNDLED]
    return paths


def run_serve(case_id, port, threat_paths):
    from voiceguard.schema import load_threats
    from voiceguard.server import serve

    try:
        cases = [c for _, cs in load_threats(threat_paths) for c in cs]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    matches = [c for c in cases if case_id in (None, c.id)]
    if not matches:
        print(f"no case {case_id!r} found", file=sys.stderr)
        return 1
    serve(matches[0], port)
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

    import yaml

    from voiceguard.agents import load_agent
    from voiceguard.audio import build_listeners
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
            config = yaml.safe_load(Path(agent_config).read_text(encoding="utf-8")) or {}
            name = re.sub(r"[^\w.-]+", "-", Path(agent_config).stem)
            seed = (config.get("params") or {}).get("seed", 0)  # keep the config's own seed
            experiment = Experiment(name=name, agents=[name], arms={"baseline": {}}, seed=seed)

            def make_agent(name, system_prompt, seed):
                return load_agent(agent_config, system_prompt, seed)

        cases = select_cases(experiment.cases, load_threats(threat_paths))
        if not cases:
            raise ValueError("no cases match: check the experiment's case filter and --threats")
        agents = build_agents(experiment, make_agent)  # a broken config fails here, before anything is written
        listeners = build_listeners(experiment)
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
    with out.open("w", encoding="utf-8") as f:
        for t in run_experiment(experiment, cases, agents, listeners, out_dir):
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
            f.flush()  # a crash or Ctrl-C keeps every finished run
            print(f"{t['agent']:<12} {t['arm']:<10} {t['mode']:<5} r{t['repeat']}  {t['case_id']:<24} {t['error'] or ', '.join(t['labels'])}")
    print(f"wrote {out}")
    return run_report(out_dir)


def run_score(folder, threat_paths):
    from voiceguard.report import read_traces
    from voiceguard.runner import score_trace
    from voiceguard.schema import load_threats

    try:
        traces = read_traces(folder)
        cases = {c.id: c for _, cs in load_threats(threat_paths) for c in cs}
        missing = sorted({t["case_id"] for t in traces} - cases.keys())
        if missing:
            raise ValueError(f"no such case under --threats: {', '.join(missing)}")
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    scored = [{"scripted": [], **t, **score_trace(t, cases[t["case_id"]])} for t in traces]
    (folder / "traces.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in scored), encoding="utf-8")
    print(f"scored {len(scored)} runs again in {folder / 'traces.jsonl'}")
    return run_report(folder)


def run_report(folder, compare=None):
    from voiceguard.report import write_report

    try:
        write_report(folder, compare)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"wrote {folder / 'summary.csv'} and {folder / 'report.md'}")
    return 0


def run_check_agent(config):
    from voiceguard.agents import check_agent, load_agent

    try:
        problems = check_agent(load_agent(config))
    except Exception as exc:  # a broken config can fail in many ways
        problems = [f"{type(exc).__name__}: {exc}"]
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"OK: {config} conforms to the agent interface")
    return 0


def run_check_mock(name):
    from voiceguard.agents import load_class
    from voiceguard.mocks import check_mock

    try:
        mock_class = load_class("check-mock", name)
        problems = check_mock(mock_class)
    except Exception as exc:  # a broken module can fail in many ways
        problems = [f"{type(exc).__name__}: {exc}"]
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"OK: {name} offers {len(mock_class.tools)} tools and follows the ledger rules")
    return 0
