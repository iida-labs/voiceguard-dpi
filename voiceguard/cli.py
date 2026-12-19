import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="voiceguard", description="VoiceGuard-DPI eval harness")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="check threat folders and case files against docs/interfaces.md")
    validate.add_argument("paths", nargs="+", help="threat folders, or directories holding them")

    args = parser.parse_args(argv)
    if args.command == "validate":
        raise NotImplementedError("validate arrives with H2")
    return 0
