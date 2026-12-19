import argparse

from . import __version__


def _stub(args: argparse.Namespace) -> int:
    print(f"{args.command} は未実装です")
    return 2


def register_commands(subparsers) -> None:
    for name in ("auth", "fetch", "ingest", "plot", "status"):
        parser = subparsers.add_parser(name)
        parser.set_defaults(handler=_stub)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pha")
    parser.add_argument("--version", action="version", version=f"pha {__version__}")
    register_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
