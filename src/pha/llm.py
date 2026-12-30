"""Optional explanations of validated report summaries."""
import hashlib
import json
import os
import re
import sys
import subprocess
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pandas as pd
import requests

from . import fmt, report, resources

from .config import get_paths

PROMPT = """あなたは{}レポートの説明を担当します。渡された記録と集計値だけを根拠にしてください。
数値は渡された表記のまま引用し、桁を増やしたり単位を変えたりしないでください。
英語の項目名や識別子、JSON の書き方（[] や null）を本文に書かないでください。
生活習慣の記録があれば、指標の変化と時期が一致するかに触れてよいですが、因果は断定しないでください。
記録がなければ生活習慣には触れないでください。
診断・病名・薬・治療には触れず、
因果関係を断定せず「〜と一致する」「〜の可能性」と表現してください。
データ品質の注意があれば触れてください。提案は実行しやすいものを2〜3個までとし、
それぞれ根拠の指標を添えてください。日本語で400字程度、Markdown の短い段落と箇条書きで書き、
最後に「医療的な評価ではありません」と記してください。"""
UNSAFE = re.compile(r"@|://|www\.|users?[/\\]|user[_ -]?id\s*[:=/]|\b[a-z0-9-]+\.[a-z]{2,}\b", re.I)
BANNED = re.compile("診断|病気|病名|治療|薬|感染|疾患")
DISABLED = "pha llm setup で有効にしてください"


def _schema(kind):
    from . import report as r

    def fields(names):
        return dict.fromkeys(names.split())

    metrics = r.SLEEP + r.ACTIVITY + r.WEEK
    quality = dict(last_sync_utc=None, transitions=[None])
    common = dict(
        date=None, error=None, units=dict.fromkeys(metrics),
        clock_origin=dict.fromkeys((r.BED, r.WAKE, r.LAST)),
        score_versions=fields("sleep recovery"), data_quality=quality,
        anomalies=[dict(fields("start_date end_date kind magnitude message"),
                        metrics=[None], values=dict.fromkeys(
                            r.anomaly.FLOORS, fields("value previous z direction peak_date")))],
    )
    if kind == "weekly":
        quality.update(low_wear_days=None, missing_wear_days=None,
                       missing=dict.fromkeys(r.WEEK))
        stats = fields("median n previous_7 delta_7 n_7 previous_28 delta_28 n_28")
        return dict(common, exercise_totals=[fields("name count minutes")], start=None, end=None, metrics=dict.fromkeys(r.WEEK, stats),
                    best_day=fields("date score"), worst_day=fields("date score"),
                    events=dict.fromkeys(r.events.KINDS),
                    correlations=[fields("x y lag n excluded rho status description ci_low ci_high p q")])
    if kind != "daily":
        raise ValueError("レポート種別が不正です")
    quality.update(fields("previous_wear_hours sleep_record_hours night_wear_hours night_coverage_pct"),
                   missing=[None])
    comparison = fields("value baseline z delta n")
    return dict(
        common,
        sleep=dict(dict.fromkeys(r.SLEEP[:5]), score=None, flags=[None],
                   components=dict.fromkeys(r.sleep_score.WEIGHTS),
                   metrics=dict.fromkeys(r.SLEEP, comparison),
                   **fields("bedtime_local waketime_local bedtime waketime")),
        recovery=dict(score=None, status=None, days_needed=None, notes=[None],
                      components=dict.fromkeys(r.recovery.WEIGHTS),
                      metrics=dict.fromkeys(r.baseline.METRICS, comparison)),
        activity=dict(dict.fromkeys(r.ACTIVITY[:-1]), date=None, last_exercise_end=None,
                      exercises=[fields("name type_name start end minutes bpm azm kcal km")],
                      metrics=dict.fromkeys(r.ACTIVITY, comparison)),
        events=[fields("kind date time utc_offset amount unit")],
        highlights=[dict(comparison, metric=None, direction=None, text=None)],
    )


def _validate(value, schema):
    if value is None:
        return
    if isinstance(schema, dict) and isinstance(value, dict):
        if value.keys() <= schema.keys():
            for key, item in value.items():
                _validate(item, schema[key])
            return
    elif isinstance(schema, list) and isinstance(value, list):
        for item in value:
            _validate(item, schema[0])
        return
    elif schema is None and isinstance(value, (int, float, str)):
        if not isinstance(value, str) or not UNSAFE.search(value):
            return
    raise ValueError("許可外の項目・形式または識別情報の可能性があるため送信しません")


MISSING = "記録なし"


def _days(n):
    return MISSING if n is None else f"{n:.0f}日"


def _measure(key, value, delta=False):
    return MISSING if value is None else report._fmt(key, value, delta)


def _daily(summary, result, quality):
    for section, title in (("sleep", "睡眠"), ("recovery", "回復"), ("activity", "前日の活動")):
        data = summary.get(section) or {}
        metrics = {}
        for key, row in (data.get("metrics") or {}).items():
            row = row or {}
            item = {
                "値": _measure(key, row.get("value")),
                "普段": _measure(key, row.get("baseline")),
                "差": _measure(key, row.get("delta"), True),
                "基準の日数": _days(row.get("n")),
            }
            if row.get("z") is not None:
                item["z"] = f"{row['z']:+.1f}"
            metrics[report.LABEL[key]] = item
        if metrics:
            result[title] = metrics
        if "score" in data and title + "スコア" not in metrics:
            result[title + "スコア"] = _measure(section + "_score", data["score"])
        if parts := data.get("components"):
            result[title + "スコアの内訳"] = {
                report.COMPONENT_NAMES[section][k]: _measure("sleep_score", v)
                for k, v in parts.items()
            }

    recovery = summary.get("recovery") or {}
    if recovery.get("status") == "learning":
        result["回復の基準に必要な残りの日数"] = _days(recovery.get("days_needed"))
    elif recovery.get("status") == "partial":
        quality["回復の評価"] = "使える指標は一部のみです"
    if recovery.get("notes"):
        result["回復の注意点"] = recovery["notes"]
    if flags := (summary.get("sleep") or {}).get("flags"):
        quality["睡眠の注意点"] = [report.FLAGS[f] for f in flags]

    result["前日の運動"] = [
        {"種類": item["type_name"], "開始時刻": item["start"],
         "時間": fmt.duration(item["minutes"], missing=MISSING),
         "平均心拍数": fmt.amount(item["bpm"], "拍/分") if item["bpm"] is not None else MISSING,
         "アクティブゾーン時間": fmt.duration(item["azm"], missing=MISSING)}
        for item in (summary.get("activity") or {}).get("exercises", [])
    ] or MISSING
    records = []
    for event in summary.get("events") or []:
        spec = report.events.KINDS[event["kind"]]
        parts = [event["date"][5:].replace("-", "/"), event.get("time"), spec.name]
        amount = event.get("amount")
        if amount is not None:
            if spec.unit in ("分", "点"):
                parts.append(fmt.amount(amount, spec.unit))
            elif spec.unit:
                parts.append(f"{amount:.2f}".rstrip("0").rstrip(".") + spec.unit)
        records.append(" ".join(filter(None, parts)))
    result["前日と当日の生活習慣の記録"] = records or MISSING

    q = summary.get("data_quality") or {}
    for key, title in (("previous_wear_hours", "前日の推定装着時間"),
                       ("night_wear_hours", "睡眠中の推定装着時間"),
                       ("sleep_record_hours", "睡眠記録の長さ")):
        quality[title] = _measure("wear_hours", q.get(key))
    quality["睡眠中の装着率"] = _measure("efficiency_pct", q.get("night_coverage_pct"))


def _weekly(summary, result, quality):
    metrics = {}
    for key, row in (summary.get("metrics") or {}).items():
        row = row or {}
        item = {"今週": _measure(key, row.get("median")), "記録日数": _days(row.get("n"))}
        for days in (7, 28):
            title = f"前{days}日"
            item[title] = _measure(key, row.get(f"previous_{days}"))
            item[title + "との差"] = _measure(key, row.get(f"delta_{days}"), True)
            item[title + "の記録日数"] = _days(row.get(f"n_{days}"))
        metrics[report.LABEL[key]] = item
    result["期間別の比較（就寝時刻の標準偏差以外は中央値）"] = metrics
    for key, title in (("best_day", "最高"), ("worst_day", "最低")):
        day = summary.get(key)
        result["回復スコアが" + title + "の日"] = (
            day["date"] + " " + _measure("recovery_score", day["score"]) if day else MISSING
        )
    result["今週の生活習慣の記録"] = {
        report.events.KINDS[k].name: f"{n:.0f}件" if n is not None else MISSING
        for k, n in (summary.get("events") or {}).items()
    } or MISSING
    result["相関の候補（全期間）"] = [
        {"組み合わせ": p["description"], "記録日数": _days(p.get("n")),
         "順位相関係数（ρ）": f"{p['rho']:.2f}" if p.get("rho") is not None else MISSING,
         "補正後の確率（q）": f"{p['q']:.2f}" if p.get("q") is not None else MISSING}
        for p in summary.get("correlations") or []
    ] or "なし"
    q = summary.get("data_quality") or {}
    quality["装着20時間未満の日数"] = _days(q.get("low_wear_days"))
    quality["装着時間不明の日数"] = _days(q.get("missing_wear_days"))


def to_readable(summary, kind, *, zone=UTC):
    q = summary.get("data_quality") or {}
    sync = pd.to_datetime(q.get("last_sync_utc"), utc=True, errors="coerce")
    quality = {"最終同期": sync.tz_convert(zone).strftime("%Y-%m-%d %H:%M（現地）")
               if pd.notna(sync) else MISSING}
    if q.get("transitions"):
        quality["時差の変化"] = q["transitions"]
    result = {"対象日": summary.get("date") or MISSING, "データ品質": quality}
    if summary.get("error"):
        result["注意"] = summary["error"]
        return result
    weekly = kind == "weekly"
    if weekly and summary.get("start"):
        result["対象期間"] = summary["start"] + "～" + summary["end"]
        del result["対象日"]
    missing = q.get("missing") or []
    quality["欠測の指標"] = [
        report.LABEL[k] + (" " + _days(missing[k]) if weekly else "") for k in missing
    ] or "なし"
    (_weekly if weekly else _daily)(summary, result, quality)
    result["逸脱"] = [
        {"期間": a["start_date"] + ("～" + a["end_date"] if a["end_date"] != a["start_date"] else ""),
         "内容": report.anomaly.display_message(a["message"])}
        for a in summary.get("anomalies") or []
    ] or "なし"
    return result


def _check_readable(value):
    if isinstance(value, dict):
        for key, item in value.items():
            _check_readable(key)
            _check_readable(item)
    elif isinstance(value, list):
        for item in value:
            _check_readable(item)
    elif not isinstance(value, str) or UNSAFE.search(value):
        raise ValueError("許可外の形式または識別情報の可能性があるため送信しません")


def build_messages(summary, kind) -> list:
    if not isinstance(summary, dict):
        raise ValueError("サマリーの形式が不正です")
    _validate(summary, _schema(kind))
    try:
        readable = to_readable(summary, kind, zone=resources.local_zone())
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError):
        raise ValueError("サマリーの形式が不正です") from None
    _check_readable(readable)
    prompt = PROMPT.format("日次" if kind == "daily" else "週次")
    return [dict(role="system", content=prompt),
            dict(role="user", content=json.dumps(readable, ensure_ascii=False, allow_nan=False))]


def _check(config):
    url = config["base_url"]
    parsed = urlsplit(url)
    env = config.get("api_key_env")
    item = config.get("api_key_keychain")
    if item is not None:
        if env is not None or not isinstance(item, str) or not item.strip() or "\0" in item:
            raise ValueError("キーの取得方法と項目名を確認してください")
        if sys.platform != "darwin":
            raise ValueError("キーチェーンは macOS 専用です")
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.query or parsed.fragment
            or "\\" in url or re.search(r"\s", url) or parsed.port == 0
            or not isinstance(config["model"], str) or not config["model"].strip()
            or (env is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", env))):
        raise ValueError("送信先・モデル名・環境変数名を確認してください")
    return parsed.hostname in ("localhost", "127.0.0.1")


def _load(paths):
    try:
        config = json.loads((paths.secrets_dir / "llm.json").read_text(encoding="utf-8"))
        _check(config)
        return config
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("LLM の設定を読み込めません。設定を確認してください") from None


def is_enabled(paths) -> bool:
    try:
        return _load(paths).get("consent") is True
    except ValueError:
        return False


def read_key(config):
    _check(config)
    item = config.get("api_key_keychain")
    if item:
        try:
            result = subprocess.run(
                ["security", "find-generic-password", "-s", item, "-w"],
                capture_output=True, text=True, timeout=30, check=True)
            if result.stdout.strip():
                return result.stdout.rstrip("\r\n")
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        raise ValueError("キーチェーンから API キーを読み取れませんでした")
    env = config.get("api_key_env")
    key = os.environ.get(env) if env else None
    if env and not key:
        raise ValueError("API キーの環境変数が未設定です")
    return key


def check_connection(config):
    key = read_key(config)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(config["base_url"].rstrip("/") + "/models",
                                   headers=headers, timeout=10, allow_redirects=False)
            return bool(key), response.status_code
    except (requests.RequestException, ValueError):
        return bool(key), None


def save_config(paths, config, consent=None):
    _check(config)
    try:
        previous = _load(paths)
    except ValueError:
        previous = {}
    if consent is None:
        config["consent"] = False
    else:
        config.update(consent=consent, consented_at=datetime.now(UTC).isoformat() if consent else None)
    # The morning advice is a separate consent. Keep it only while the destination is unchanged.
    keep = consent is True and previous.get("advice") is True and previous.get("base_url") == config["base_url"]
    config.update(advice=keep, advice_consented_at=previous.get("advice_consented_at") if keep else None)
    write_config(paths, config)


def write_config(paths, config):
    _check(config)
    paths.secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    (paths.secrets_dir / "llm.json").write_text(json.dumps(config), encoding="utf-8")


def _command(args):
    paths = get_paths()
    try:
        if args.action == "setup":
            config = dict(base_url=args.base_url.rstrip("/"), model=args.model,
                          api_key_env=args.api_key_env)
            if args.api_key_keychain is not None:
                if sys.platform != "darwin":
                    print("キーチェーンは macOS 専用です", file=sys.stderr)
                    return 1
                config["api_key_keychain"] = args.api_key_keychain
        else:
            config = _load(paths)
            if not config:
                print("未設定（無効）")
                return 0
        local = _check(config)
        print("手元で処理（外部送信なし）" if local else "外部サービスに送信")
        print(f"送信先 {config['base_url']}/chat/completions　モデル {config['model']}")
        if config.get("api_key_keychain"):
            print("キーチェーンの項目名", config["api_key_keychain"])
        else:
            print("API キーの環境変数", config.get("api_key_env") or "なし")
        if args.action == "setup":
            print("送信する健康情報は日次・週次サマリーの JSON のみです。"
                  "日時、睡眠・回復・活動の指標、データ品質、逸脱、生活習慣の記録（日次は種類・日時・量、"
                  "週次は件数）、週次の全期間の相関候補を含みます。"
                  "手入力のメモ・生データ・識別子・位置情報は送りません。")
            consent = args.yes or input("送信に同意しますか [y/N] ").strip().lower() == "y"
            save_config(paths, config, consent)
        elif args.action == "disable":
            save_config(paths, config)
        print("有効" if config.get("consent") is True else "無効", config.get("consented_at") or "")
        return 0
    except (ValueError, OSError, EOFError):
        print("LLM の設定を確認・保存できませんでした。入力と保存先を確認してください", file=sys.stderr)
        return 1


def register(subparsers):
    commands = subparsers.add_parser("llm").add_subparsers(dest="action", required=True)
    setup = commands.add_parser("setup")
    setup.add_argument("--base-url", required=True)
    setup.add_argument("--model", required=True)
    keys = setup.add_mutually_exclusive_group()
    keys.add_argument("--api-key-env")
    keys.add_argument("--api-key-keychain")
    setup.add_argument("--yes", action="store_true")
    for parser in (setup, commands.add_parser("status"), commands.add_parser("disable")):
        parser.set_defaults(handler=_command)


def _filter(text):
    sentences = re.split(r"(?<=[。！？!?\n])|(?<=\.)(?=\s)", text)
    kept = [s for s in sentences if not BANNED.search(s)]
    if len(kept) != len(sentences):
        return "※ 禁止語を含む文を除きました。\n\n" + "".join(kept).strip()
    return text


def explain(summary, kind, paths) -> dict:
    return send(paths, build_messages(summary, kind))


def send(paths, messages) -> dict:
    """Send already validated messages to the configured service and log both sides."""
    config = _load(paths)
    if config.get("consent") is not True:
        raise ValueError(DISABLED)
    key = read_key(config)
    url = config["base_url"]
    body = dict(model=config["model"], messages=messages, temperature=0.2)
    now = datetime.now(UTC)
    result = dict(model=body["model"], base_url=url, sent_at=now.isoformat(),
                  payload_sha256=hashlib.sha256(messages[1]["content"].encode()).hexdigest())
    directory = paths.data_dir / "llm_log"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    filename = directory / now.strftime("%Y%m%d-%H%M%S.json")
    try:
        log = filename.open("x", encoding="utf-8")
    except FileExistsError:
        log = filename.with_stem(now.strftime("%Y%m%d-%H%M%S-%f")).open("x", encoding="utf-8")
    with log:
        record = dict(result, request=body, response=None)
        try:
            with requests.Session() as session:
                session.trust_env = False  # Avoid ambient proxies and .netrc credentials.
                headers = {"Authorization": f"Bearer {key}"} if key else {}
                response = session.post(url + "/chat/completions", json=body,
                                        headers=headers, timeout=60, allow_redirects=False)
                if response.status_code != 200:
                    raise ValueError
                raw = response.json()["choices"][0]["message"]["content"]
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError
                record["response"] = raw.replace(key, "[非表示]") if key else raw
                result["text"] = _filter(record["response"])
        except requests.Timeout:
            raise ValueError("LLM の応答がタイムアウトしました") from None
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, OverflowError):
            raise ValueError("LLM への送信または応答の読み取りに失敗しました") from None
        finally:
            json.dump(record, log, ensure_ascii=False, indent=2)
    return result
