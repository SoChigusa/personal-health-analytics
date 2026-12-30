import argparse

from . import __version__


def _token_provider_factory(paths):
    from .auth import get_access_token

    return lambda: get_access_token(paths)


def register_commands(subparsers) -> None:
    from . import advice, anomaly, auth, backfill, correlate, daily, demo, events, experiment, llm, mail, report, suggest, fetch, ingest, plot, quality, recovery, sleep, sync
    from .dashboard import register as register_dashboard

    auth.register(subparsers)
    mail.register(subparsers)
    fetch.register(subparsers, _token_provider_factory)
    ingest.register(subparsers)
    plot.register(subparsers)
    demo.register(subparsers)
    sync.register(subparsers, _token_provider_factory)
    backfill.register(subparsers, _token_provider_factory)
    quality.register(subparsers)
    sleep.register(subparsers)
    recovery.register(subparsers)
    events.register(subparsers)
    correlate.register(subparsers)
    anomaly.register(subparsers)
    report.register(subparsers)
    suggest.register(subparsers)
    experiment.register(subparsers)
    llm.register(subparsers)
    advice.register(subparsers)
    daily.register(subparsers)
    from . import schedule
    schedule.register(subparsers)
    register_dashboard(subparsers)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pha")
    parser.add_argument("--version", action="version", version=f"pha {__version__}")
    register_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
