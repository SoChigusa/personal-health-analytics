"""Optional explanations of validated report summaries."""
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime
from urllib.parse import urlsplit

import requests

from .config import get_paths

PROMPT = """あなたは{}レポートの説明を担当します。渡された JSON の数値だけを根拠にし、
数値を引用するときは JSON の値をそのまま使ってください。診断・病名・薬・治療には触れず、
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
    quality = fields("last_sync_utc")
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
        return dict(common, start=None, end=None, metrics=dict.fromkeys(r.WEEK, stats),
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


def build_messages(summary, kind) -> list:
    if not isinstance(summary, dict):
        raise ValueError("サマリーの形式が不正です")
    _validate(summary, _schema(kind))
    prompt = PROMPT.format("日次" if kind == "daily" else "週次")
    return [dict(role="system", content=prompt),
            dict(role="user", content=json.dumps(summary, ensure_ascii=False, allow_nan=False))]


def _check(config):
    url = config["base_url"]
    parsed = urlsplit(url)
    env = config.get("api_key_env")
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


def _command(args):
    paths = get_paths()
    try:
        if args.action == "setup":
            config = dict(base_url=args.base_url.rstrip("/"), model=args.model,
                          api_key_env=args.api_key_env)
        else:
            config = _load(paths)
            if not config:
                print("未設定（無効）")
                return 0
        local = _check(config)
        print("手元で処理（外部送信なし）" if local else "外部サービスに送信")
        print(f"送信先 {config['base_url']}/chat/completions　モデル {config['model']}")
        print("API キーの環境変数", config.get("api_key_env") or "なし")
        if args.action == "setup":
            print("送信する健康情報は日次・週次サマリーの JSON のみです。"
                  "日時、睡眠・回復・活動の指標、データ品質、逸脱、イベント（日次は種類・時刻・量、"
                  "週次は件数）、週次の全期間の相関候補を含みます。"
                  "生データ・識別子・位置情報は送りません。")
            consent = args.yes or input("送信に同意しますか [y/N] ").strip().lower() == "y"
            config.update(consent=consent, consented_at=datetime.now(UTC).isoformat() if consent else None)
        elif args.action == "disable":
            config["consent"] = False
        if args.action != "status":
            paths.secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            (paths.secrets_dir / "llm.json").write_text(json.dumps(config), encoding="utf-8")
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
    setup.add_argument("--api-key-env")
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
    config = _load(paths)
    if config.get("consent") is not True:
        raise ValueError(DISABLED)
    messages = build_messages(summary, kind)
    env = config.get("api_key_env")
    key = os.environ.get(env) if env else None
    if env and not key:
        raise ValueError("API キーの環境変数が未設定です")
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
