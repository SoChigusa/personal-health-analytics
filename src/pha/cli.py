import argparse

from . import __version__


def _stub(args: argparse.Namespace) -> int:
    print(f"{args.command} は未実装です")
    return 2


def _token_provider_factory(paths):
    from .auth import get_access_token

    return lambda: get_access_token(paths)


def register_commands(subparsers) -> None:
    from . import auth, fetch

    auth.register(subparsers)
    fetch.register(subparsers, _token_provider_factory)
    for name in ("ingest", "plot", "status"):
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
