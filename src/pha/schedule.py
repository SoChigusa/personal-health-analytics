"""Register the current user's daily job with the OS scheduler."""

import argparse
from datetime import UTC, datetime, time, timedelta
import signal
from time import sleep
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET

from . import config

LABEL = "io.github.pha.daily"
TASK = "PersonalHealthDaily"
MARK = " # pha-daily"
WARNING = "手動で登録した同期が見つかりました。pha daily が同期も行うので、二重に動かしたくなければ削除してください"


def _time(value):
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise argparse.ArgumentTypeError("時刻は 00:00〜23:59 の HH:MM で指定してください")
    return value


def _command(weekly):
    python = Path(sys.executable).absolute()  # Keep the venv symlink.
    exe = python.with_name("pha.exe" if sys.platform == "win32" else "pha")
    cmd = [str(exe)] if exe.is_file() and os.access(exe, os.X_OK) else [str(python), "-m", "pha"]
    if weekly is None:
        return cmd + ["dashboard", "--lan", "--port", "8501"]
    return cmd + ["daily", "--weekly", weekly]


def _run(cmd, *, data=None, check=True):
    result = subprocess.run(cmd, input=data, capture_output=True, shell=False)
    if check and result.returncode:
        raise RuntimeError(f"{cmd[0]} 失敗 {result.stderr.decode(errors='replace').strip()}")
    return result


def _status(registered, time, emit):
    emit(f"登録済み 毎日 {time or '時刻不明'}" if registered else "未登録")


def _mac(args, cwd, env, data, emit):
    dashboard = getattr(args, "dashboard", False)
    label = "io.github.pha.dashboard" if dashboard else LABEL
    path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    domain = f"gui/{os.getuid()}"
    remove = ["launchctl", "bootout", domain, str(path)]
    if args.action == "status":
        loaded = _run(["launchctl", "print", f"{domain}/{label}"], check=False)
        if dashboard:
            emit("ダッシュボード " + ("登録済み" if not loaded.returncode else "未登録"))
            return
        time = None
        if path.exists():
            interval = plistlib.loads(path.read_bytes())["StartCalendarInterval"]
            time = f"{interval['Hour']:02}:{interval['Minute']:02}"
            if loaded.returncode:
                emit(f"設定ファイルあり（{time}）、launchd への登録を確認できません")
        _status(loaded.returncode == 0, time, emit)
        emit("スリープ中に予定時刻を過ぎた場合は、復帰後に実行されます。")
        try:
            _manual(_read_cron(), emit)
        except (OSError, RuntimeError) as exc:
            emit(f"手動同期の確認失敗 {exc}")
        return
    if args.action == "uninstall":
        if path.exists():
            _bootout(remove, domain, label)
            path.unlink()
        return

    if dashboard:
        trigger = dict(RunAtLoad=True, KeepAlive=True)
    else:
        hour, minute = map(int, args.time.split(":"))
        trigger = dict(StartCalendarInterval=dict(Hour=hour, Minute=minute))
    logs = data / "logs"
    content = plistlib.dumps(dict(
        Label=label, ProgramArguments=_command(None if dashboard else args.weekly),
        **trigger,
        WorkingDirectory=str(cwd),
        EnvironmentVariables=dict(env, PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
        StandardOutPath=os.devnull if dashboard else str(logs / "launchd.out"),
        StandardErrorPath=os.devnull if dashboard else str(logs / "launchd.err"),
    ))
    bootstrap = ["launchctl", "bootstrap", domain, str(path)]
    fallback = ["launchctl", "load", "-w", str(path)]
    if args.dry_run:
        emit(path, content.decode(), sep="\n")
        if path.exists():
            emit(shlex.join(remove))
        emit(shlex.join(bootstrap), "||", shlex.join(fallback))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    if path.exists():
        _bootout(remove, domain, label)
    path.write_bytes(content)
    if _run(bootstrap, check=False).returncode:
        _run(fallback)


def _bootout(cmd, domain, label):
    if _run(cmd, check=False).returncode:
        if not _run(["launchctl", "print", f"{domain}/{label}"], check=False).returncode:
            raise RuntimeError("launchd の登録を解除できません")


def _read_cron():
    result = _run(["crontab", "-l"], check=False)
    if result.returncode == 0:
        return os.fsdecode(result.stdout)
    error = result.stderr.decode(errors="replace").strip()
    if result.returncode == 1 and not result.stdout and re.fullmatch(
        r"(?:crontab: )?no crontab for .+", error, re.I
    ):
        return ""
    raise RuntimeError(f"crontab 読み込み失敗 {error}")


def _manual(table, emit):
    for line in table.split("\n"):
        if re.search(r"""(?:^|[/\s])pha['"]?\s+sync(?:\s|$)""", line.partition("#")[0]):
            emit(WARNING)
            break


def _owned(line):
    return line.rstrip().endswith(MARK) and not line.lstrip().startswith("#")


def _lines(table):
    # Split only at LF so unrelated entries survive byte for byte.
    return re.findall(r"[^\n]*\n|[^\n]+$", table)


def _linux(args, cwd, env, data, emit):
    table = "" if getattr(args, "dry_run", False) else _read_cron()
    lines = _lines(table)
    jobs = [line for line in lines if _owned(line)]
    if args.action != "uninstall":
        emit("cron の通知（notify-send）には DISPLAY / DBUS_SESSION_BUS_ADDRESS が必要な場合があります。")
    if args.action == "status":
        match = re.match(r"\s*(\d+)\s+(\d+)\s", jobs[0]) if jobs else None
        _status(bool(jobs), f"{int(match[2]):02}:{int(match[1]):02}" if match else None, emit)
        _manual(table, emit)
        return
    other = "".join(line for line in lines if not _owned(line))
    if other and not other.endswith("\n"):
        other += "\n"
    entry = ""
    if args.action == "install":
        hour, minute = map(int, args.time.split(":"))
        command = shlex.join(["env", *(f"{k}={v}" for k, v in env.items()), *_command(args.weekly)])
        command = f"cd {shlex.quote(str(cwd))} && {command}"
        if "\n" in command or "\r" in command:
            raise ValueError("cron のパスに改行は使えません")
        command = command.replace("%", r"\%")
        entry = f"{minute} {hour} * * * {command}{MARK}\n"
        if args.dry_run:
            emit(entry, end="")
            return
    elif not jobs:
        return
    if jobs:
        # Keep the original position relative to cron environment assignments.
        index = lines.index(jobs[0])
        prefix = "".join(lines[:index])
        updated = prefix + entry + other[len(prefix):]
    else:
        updated = other + entry
    kept = "".join(line for line in _lines(updated) if not _owned(line))
    if (kept != other or "\0" in updated
            or (entry and len(os.fsencode(entry)) > 998)):
        raise ValueError("crontab の内容を検証できません")
    if updated != table:
        _run(["crontab", "-"], data=os.fsencode(updated))


def _windows(args, cwd, env, data, emit):
    dashboard = getattr(args, "dashboard", False)
    task = "PersonalHealthDashboard" if dashboard else TASK
    if args.action == "status":
        query = ["schtasks", "/Query", "/TN"]
        result = _run(query + [task, "/XML"], check=False)
        if dashboard:
            emit("ダッシュボード " + ("登録済み" if not result.returncode else "未登録"))
            return
        time = None
        if not result.returncode:
            root = ET.fromstring(result.stdout)
            start = root.findtext(".//{*}CalendarTrigger/{*}StartBoundary")
            if start:
                time = start.partition("T")[2][:5]
        _status(not result.returncode, time, emit)
        if not _run(query + ["PersonalHealthSync"], check=False).returncode:
            emit(WARNING)
        return
    if args.action == "uninstall":
        _run(["schtasks", "/Delete", "/TN", task, "/F"])
        return
    # /TR has no working directory or environment options.
    action = subprocess.list2cmdline([
        sys.executable, "-m", "pha.schedule", str(cwd),
        env.get("PHA_DATA_DIR", ""), env.get("PHA_OUTPUT_DIR", ""),
        *_command(None if dashboard else args.weekly),
    ])
    cmd = ["schtasks", "/Create", "/TN", task, "/SC", *(["ONLOGON"] if dashboard else ["DAILY", "/ST", args.time]),
           "/TR", action, "/F"]
    if args.dry_run:
        emit(subprocess.list2cmdline(cmd))
    else:
        _run(cmd)


def _last_run(data, emit):
    path = data / "state/daily.json"
    if path.is_file():
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("stages"), dict):
            raise ValueError("前回の実行記録の形式が不正です")
        emit("前回の実行", _local_time(state.get("last_run_utc")))
        for stage, result in state["stages"].items():
            emit(f"  {STAGES.get(stage, stage)} {RESULTS.get(result, result)}")


STAGES = {"sync": "差分同期", "daily": "日次レポート", "weekly": "週次レポート",
          "suggest": "提案の更新", "notify": "通知", "mail": "メール",
          "history": "過去の履歴の取り込み"}
RESULTS = {"success": "成功", "skipped": "省略", "failed": "失敗", "auth_error": "再ログインが必要",
           "sent": "送信", "unavailable": "利用不可", "disabled": "無効",
           "readonly": "保存先に書き込めない",
           "waiting": "今朝の睡眠データ待ち",
           "waking": "起きたことの確認待ち", "done": "完了", "paused": "中断（次回続けます）"}


def _local_time(value):
    from datetime import datetime

    from .resources import local_zone
    try:
        return datetime.fromisoformat(value).astimezone(local_zone()).strftime("%Y-%m-%d %H:%M（現地）")
    except (TypeError, ValueError):
        return "時刻不明"


def execute(args):
    from io import StringIO
    output, errors = StringIO(), StringIO()

    def emit(*values, file=None, **kwargs):
        print(*values, file=errors if file else output, **kwargs)

    code = _execute(args, emit)
    return code, output.getvalue(), errors.getvalue()


def _handle(args):
    code, output, errors = execute(args)
    print(output, end="")
    print(errors, end="", file=sys.stderr)
    return code


def _execute(args, emit):
    try:
        paths = config.get_paths()
        cwd = config.ROOT if (config.ROOT / "pyproject.toml").is_file() else Path.home()
        env = {key: str(path.absolute()) for key, path in (
            ("PHA_DATA_DIR", paths.data_dir), ("PHA_OUTPUT_DIR", paths.output_dir)
        ) if os.getenv(key)}
        backend = {"darwin": _mac, "win32": _windows, "linux": _linux}.get(sys.platform)
        if backend is None:
            raise ValueError(f"未対応の OS {sys.platform}")
        data = paths.data_dir.absolute()
        dashboard = getattr(args, "dashboard", False)
        manual = "ダッシュボードは pha dashboard --lan --port 8501 で手動で起動してください。"
        if dashboard and backend is _linux:
            emit(manual)
            return 0
        if args.action == "status" and backend is not _linux:
            backend(argparse.Namespace(action="status", dashboard=True), cwd, env, data, emit)
        try:
            backend(args, cwd, env, data, emit)
            if backend is _linux and args.action == "status":
                emit(manual)
        except FileNotFoundError as exc:
            if backend is not _linux or exc.filename not in (None, "crontab"):
                raise
            message = ("crontab が見つかりません。cron をインストールするか、"
                       "systemd のタイマーなど別の方法で pha daily を定期実行してください")
            if args.action != "status":
                emit(message, file=sys.stderr)
                return 1
            emit(message)
        if args.action == "status":
            _last_run(data, emit)
        elif args.action == "uninstall":
            emit("定期実行を解除しました")
        elif not args.dry_run:
            emit("ダッシュボードを登録しました" if dashboard else f"毎日 {args.time} に登録しました")
        return 0
    except (OSError, ValueError, RuntimeError, ET.ParseError, plistlib.InvalidFileException) as exc:
        emit(f"定期実行の処理に失敗しました {exc}", file=sys.stderr)
        return 1


def loop_settings():
    try:
        clock = _time(os.getenv("PHA_DAILY_TIME", "07:30"))
    except argparse.ArgumentTypeError as exc:
        raise ValueError(f"PHA_DAILY_TIME: {exc}") from None
    weekly = os.getenv("PHA_WEEKLY", "auto")
    if weekly not in ("auto", "always", "never"):
        raise ValueError("PHA_WEEKLY は auto, always, never から選んでください")
    return time.fromisoformat(clock), weekly


def retry_interval():
    value = os.getenv("PHA_RETRY_MINUTES", "30")
    if not value.isdigit() or not 5 <= int(value) <= 180:
        raise ValueError("PHA_RETRY_MINUTES は 5〜180 の整数で指定してください")
    return timedelta(minutes=int(value))


def waiting(data, day, now=None):
    """Whether today's run should run again soon.

    It waits for last night's sleep to arrive, and for a few hours after the morning mail
    it watches for the rest of a night that was cut short by a trip out of bed.
    """
    try:
        state = json.loads((data / "state/daily.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict):
        return False
    if state.get("waiting_date") == day.isoformat():
        return True
    try:
        until = datetime.fromisoformat(state["watch_until"])
    except (KeyError, TypeError, ValueError):
        return False
    return now is not None and now.timestamp() < until.timestamp()


def last_run(data, zone):
    state = json.loads((data / "state/daily.json").read_text(encoding="utf-8"))
    return datetime.fromisoformat(state["last_run_utc"]).astimezone(zone)


def last_date(data, zone):
    try:
        state = json.loads((data / "state/daily.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("last_run_utc"), str):
        raise ValueError("前回の実行日時が不明です")
    return datetime.fromisoformat(state["last_run_utc"]).astimezone(zone).date()


def next_run(now, clock, last):
    day = now.date()
    if last == day:
        day += timedelta(days=1)
    target = datetime.combine(day, clock, now.tzinfo)
    # Resolve a skipped spring hour and compare instants across the autumn fold.
    target = target.astimezone(UTC).astimezone(now.tzinfo)
    return now if target.timestamp() <= now.timestamp() else target


def _terminate(signum, frame):
    raise SystemExit(0)


def _loop(args):
    from . import daily, resources

    signal.signal(signal.SIGTERM, _terminate)
    try:
        zone = resources.local_zone()
        clock, weekly = loop_settings()
        interval = retry_interval()
        data = config.get_paths().data_dir
        from . import record_page
        if record_port := record_page.port():
            try:
                record_page.serve(record_port)
                print(f"記録の入力ページを開始 ポート {record_port}", flush=True)
            except OSError:
                print(f"記録の入力ページを開始できません（ポート {record_port}）", flush=True)
        job = argparse.Namespace(no_sync=False, no_notify=False, dry_run=False, weekly=weekly,
                                 wait_for_today=True)
        attempted = ran = None
        while True:
            now = datetime.now(zone)
            last = last_date(data, zone)
            target = next_run(now, clock, attempted if attempted == now.date() else last)
            if last == now.date() and waiting(data, now.date(), now):
                # Retry until last night's sleep arrives, also after a restart, but never
                # before PHA_DAILY_TIME. The saved state decides, not this process's memory.
                retry = max(filter(None, (last_run(data, zone), ran))) + interval
                earliest = next_run(now.replace(hour=0, minute=0, second=0, microsecond=0), clock, None)
                target = min(target, max(retry, earliest))
            if target.timestamp() <= now.timestamp():
                target = now
            delay = target.timestamp() - now.timestamp()
            if delay > 0:
                print(f"次回の実行予定 {target:%Y-%m-%d %H:%M %Z}", flush=True)
                sleep(delay)
                continue  # Check for a manual run while sleeping.
            print(f"毎朝の処理を開始 {now:%Y-%m-%d %H:%M %Z}", flush=True)
            attempted, ran = now.date(), now  # Avoid a tight loop if saving the state fails.
            code, lines = daily.execute(job)
            print(*lines, f"終了コード {code}", sep="\n", flush=True)
    except (OSError, ValueError, LookupError) as exc:
        print(f"定期実行を開始・継続できません。時刻・地域・実行記録を確認してください（{type(exc).__name__}）")
        return 1


def register(subparsers):
    parser = subparsers.add_parser("schedule", help="日次処理の定期実行")
    parser.set_defaults(handler=_handle)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("run", help="毎日の処理を常駐して実行します").set_defaults(handler=_loop)
    install = actions.add_parser("install",
                                 help="毎日の実行時刻と週次レポートの設定を登録・更新します")
    install.add_argument("--time", type=_time, default="07:30",
                         help="毎日の実行時刻（00:00〜23:59、既定は 07:30）")
    install.add_argument("--weekly", choices=("auto", "always", "never"), default="auto",
                         help="週次レポートを作る日（auto は現地の月曜日のみ、always は毎回、never は作成なし。既定は auto）")
    install.add_argument("--dry-run", action="store_true",
                         help="登録内容を表示し、設定は変更しません")
    actions.add_parser("status",
                       help="登録状況と前回の実行結果を表示します")
    uninstall = actions.add_parser("uninstall",
                       help="定期実行を解除します")

    for command in (install, uninstall):
        command.add_argument("--dashboard", action="store_true", help="ダッシュボードの常時起動を対象にします")


if __name__ == "__main__":
    # Windows Task Scheduler passes these as separate arguments, without cmd.exe.
    cwd, data, output, *command = sys.argv[1:]
    if data:
        os.environ["PHA_DATA_DIR"] = data
    if output:
        os.environ["PHA_OUTPUT_DIR"] = output
    raise SystemExit(subprocess.call(command, cwd=cwd, shell=False))
