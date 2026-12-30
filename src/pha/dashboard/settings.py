"""Local account and automation controls."""
from argparse import Namespace
from contextlib import closing
import csv
from datetime import datetime, time
from io import StringIO
import os
import sqlite3
import sys

import streamlit as st

from pha import __version__, auth, events, fmt, ingest, mail, schedule
from pha.config import READONLY, in_container, storage_writable
from pha.dashboard.access import access_key, local_url
from pha.labels import NAMES
from pha.schema import DB_FILENAME
from pha.resources import local_zone

LOGIN = "再ログインが必要です。「設定」で Google にサインインしてください。"


def refresh(message):
    st.session_state.notice = message
    st.cache_data.clear()
    st.rerun()


def sidebar(paths):
    from pha import daily

    with st.sidebar:
        if not storage_writable(paths):
            st.error(READONLY + "。同期と記録の保存ができません。")
        try:
            last = daily.stale(paths, datetime.now(local_zone()))
        except (OSError, sqlite3.Error, ValueError):
            last = None
        if last:
            st.warning(f"機器のデータが {last.astimezone(local_zone()):%m/%d %H:%M} から届いていません。"
                       "スマホで Google Health アプリを開いて同期してください。"
                       "機器が保存できるのはおよそ7日分です。")
        if st.button("今すぐ同期", key="sync_now"):
            messages = []
            with st.status("同期中…") as status:
                def progress(name, outcome):
                    safe = f"{NAMES.get(name, name)} {outcome}"
                    messages.append(safe)
                    st.text(safe)

                result = daily._sync(paths, local_zone(), progress)
                status.update(label="同期終了", state="complete" if result == "success" else "error")
            st.session_state.sync_result = result, messages
            st.cache_data.clear()
            st.rerun()
        if "sync_result" in st.session_state:
            result, messages = st.session_state.sync_result
            with st.expander("同期の結果", expanded=result != "success"):
                if result != "auth_error":
                    st.text("\n".join(messages))
                if result == "busy":
                    st.warning("同期または毎朝の処理を実行中です。")
                elif result == "auth_error":
                    st.warning(LOGIN)
                elif result == "failed":
                    st.error("同期に失敗した項目があります。")
                elif result == "readonly":
                    st.error(READONLY + "。")


def account(paths):
    st.subheader("Google へのサインイン")
    client, exists, saved = auth.login_status(paths)
    if saved:
        st.text(f"サインイン済み（トークン保存日時 {saved.astimezone(local_zone()):%Y-%m-%d %H:%M %z}）")
        confirm = st.checkbox("保存したトークンを削除する")
        if st.button("サインアウト", disabled=not confirm):
            auth.logout(paths)
            st.session_state.pop("login", None)
            refresh("サインアウトしました。")
    else:
        st.text("未サインイン")
    if not exists:
        st.info("README 第4節を参照し、次の場所にファイルを置いてください。")
        st.code(str(client))
        st.button("設定を再確認")
        return
    st.caption("client_secret.json あり")
    try:
        cfg = auth._client(paths)
        if st.button("サインイン"):
            st.session_state.login = ("account", auth.start_login(paths))
        login_flow(paths, cfg, "account", auth.DEFAULT_SCOPES)
    except (auth.AuthError, OSError, ValueError):
        st.error("サインインできませんでした。設定ファイルと許可を確認し、時間切れの場合はやり直してください。")


def login_flow(paths, cfg, place, scopes):
    """Show the link and both ways to finish, next to the button that started it."""
    pending = st.session_state.get("login")
    if not pending or pending[0] != place:
        return
    st.link_button("Google で許可する（新しいタブ）", pending[1])
    st.caption("許可したあと「このサイトにアクセスできません」と表示されるのは正常です。"
               "そのページのアドレス欄の URL をすべてコピーし、下の欄に貼り付けて「完了」を押してください。"
               "URL は数分で無効になるので、早めに貼り付けてください。")
    with st.form(f"callback_{place}", clear_on_submit=True):
        url = st.text_input("許可後の転送先 URL（ページが開かなくてもアドレスをコピー）", type="password")
        if st.form_submit_button("完了"):
            auth.complete_login(paths, url)
            finished()
    if not in_container() and not cfg["is_web"] and st.button("ブラウザでの許可を待ち受ける", key=f"wait_{place}"):
        with st.spinner(f"ブラウザで許可してください（最長{fmt.duration(2)}）"):
            auth._loopback(paths, cfg, 120, lambda url: st.link_button("Google を開く", url), scopes=scopes)
        finished()


def finished():
    st.session_state.pop("login", None)
    st.session_state.pop("sync_result", None)
    refresh("サインインしました。")


def email_settings(paths):
    st.subheader("メール")
    token = mail.identity(paths)
    try:
        cfg = mail.settings(paths)
        st.text("自動送信 " + ("有効" if cfg["enabled"] else "無効"))
        st.text("宛先 " + token.get("email", "未取得"))
        st.text("gmail.send " + ("許可あり" if auth.has_mail_scope(token) else "許可なし"))
        if not mail.ready(token):
            st.info(mail.LOGIN)
        elif cfg["enabled"] and cfg.get("account") != token["email"]:
            st.warning("アカウントが変わったため送信を停止しています。設定を保存し直してください。")
        if st.button("メール送信の権限を追加してサインイン"):
            st.session_state.login = ("mail", auth.start_login(paths, auth.MAIL_SCOPES))
        try:
            if st.session_state.get("login", ("",))[0] == "mail":
                login_flow(paths, auth._client(paths), "mail", auth.MAIL_SCOPES)
        except (auth.AuthError, OSError, ValueError):
            st.error("サインインできませんでした。Gmail API の有効化と「データアクセス」の設定を確認し、やり直してください。")
        if in_container():
            st.caption("スマホ用の URL に NAS の名前または IP アドレスとポートを入力してください。鍵付きリンクは転送しないでください。")
            if not cfg["mobile_url"]:
                st.warning("スマホ用の URL が未入力のため、メールに記録ボタンは付きません。")
        else:
            st.caption("同じ Wi-Fi の機器から開けます。外出先では使えません。通信は暗号化されません。鍵付きリンクを他人に転送しないでください。macOS のファイアウォールが受信許可を求める場合があります。")
        if os.getenv("PHA_DASHBOARD_LAN") == "1" and (cfg["mobile_url"] or not in_container()):
            base = (cfg["mobile_url"] or local_url()).rstrip("/")
            st.text("ブックマーク用のアドレス（スマホと Mac のブラウザで登録してください）")
            st.code(f"{base}/?key={access_key(paths)}", language=None)
        if st.button("アクセス鍵を再生成"):
            st.session_state.dashboard_key = access_key(paths, rotate=True)
            st.success("古いリンクは無効になりました。")
        with st.form("mail"):
            for key, label in (("daily", "日次レポート"), ("weekly", "週次レポート"),
                               ("expiry", "期限切れのお知らせ（期限が分かる場合に事前通知）")):
                cfg[key] = st.checkbox(label, value=cfg[key])
            if not in_container():
                cfg["dashboard_url"] = st.text_input("ダッシュボードの URL", cfg["dashboard_url"])
            cfg["mobile"] = st.checkbox("スマホから記録する" if in_container() else "スマホから記録する（家の Wi-Fi）", cfg["mobile"])
            cfg["mobile_url"] = st.text_input(
                "スマホ用の URL" if in_container() else "スマホ用の URL（空欄なら自動）",
                cfg["mobile_url"], placeholder="http://NASの名前.local:8501" if in_container() else local_url())
            enable = st.form_submit_button("保存して有効化", disabled=not mail.ready(token))
            disable = st.form_submit_button("無効化")
            if enable or disable:
                mail.save(paths, dict(cfg, enabled=enable))
                refresh("メール設定を保存しました。")
        if st.button("テストメールを送る", disabled=not mail.ready(token)):
            mail.send_test(paths)
            st.success("テストメールを送信しました。")
    except mail.MailError as exc:
        st.error(str(exc))
    except auth.AuthError:
        st.error("サインイン用ファイルとメール設定を確認してください。")


def ai(paths):
    from pha import llm

    st.subheader("AI による説明")
    try:
        current = llm._load(paths)
    except ValueError:
        st.warning("保存済みの設定を読み込めません。再設定してください。")
        current = {}
    st.text("有効" if current.get("consent") is True else "無効")
    if current:
        st.text(f"送信先 {current['base_url']}　モデル {current['model']}")
    presets = {"OpenAI": "https://api.openai.com/v1", "手元の LLM": "http://localhost:11434/v1", "任意の URL": ""}
    old = current.get("base_url", presets["OpenAI"])
    index = next((i for i, value in enumerate(presets.values()) if value == old), 2)
    choice = st.selectbox("送信先", list(presets), index=index)
    url = presets[choice] or st.text_input("送信先 URL", old if index == 2 else "")
    model = st.text_input("モデル名", current.get("model", ""))
    methods = {"キーなし": None, "環境変数名": "api_key_env"}
    if not in_container() and sys.platform == "darwin":
        methods["キーチェーンの項目名"] = "api_key_keychain"
    fields = list(methods.values())
    if url == old and any(current.get(k) for k in fields[1:]):
        index = next(i for i, k in enumerate(fields) if current.get(k))
    elif url == presets["OpenAI"]:
        index = len(fields) - 1  # keychain on macOS, environment variable elsewhere
    else:
        index = 0
    method = st.radio("API キーの取得方法", list(methods), index=index, key="method_" + url)
    defaults = dict(api_key_env="OPENAI_API_KEY", api_key_keychain="openai-api-key")
    config = dict(base_url=url.rstrip("/"), model=model)
    if field := methods[method]:
        saved = current.get(field) if url == old else None
        config[field] = st.text_input(method, saved or (defaults[field] if url == presets["OpenAI"] else ""),
                                      help="キー自体は入力しないでください。")
    st.caption("接続確認では指定先の /models にキーを使って問い合わせます。健康データは送りません。送信先が信頼できることを確認してください。")
    if st.button("接続を確認"):
        try:
            found, code = llm.check_connection(config)
            st.text("API キーを読み取れました" if found else "キーなし")
            st.text(f"HTTP {code}" if code else "接続できませんでした")
        except ValueError:
            st.error("送信先、モデル名、キーの取得方法と読み取り権限を確認してください。")
    st.write("説明の作成時に日次・週次の集計（日時、睡眠・回復・活動、品質、逸脱、生活習慣の種類・日時・量や件数、相関候補）を送ります。メモ、生データ、識別子、位置情報は送りません。")
    agreed = st.checkbox(f"{url or '（送信先が未入力）'}（モデル {model.strip() or '未入力'}）に集計を送ることに同意する")
    ready = agreed and bool(url.strip()) and bool(model.strip())
    try:
        if st.button("有効にする", disabled=not ready) and ready:
            llm.save_config(paths, config, True)
            refresh("説明を有効にしました。")
        if st.button("無効にする", disabled=not current):
            llm.save_config(paths, current)
            refresh("説明を無効にしました。")
    except (ValueError, OSError):
        st.error("入力内容と設定の保存先を確認してください。")
    morning_advice(paths, current)


def morning_advice(paths, current):
    from pha import advice

    st.markdown("**毎朝の助言**")
    on = advice.enabled(paths)
    st.text("有効" if on else "無効（既定）")
    st.write("有効にすると、毎朝メールを作るときに1回だけ、上の送信先に集計値を自動で送り、"
             "今日できる行動の助言をメールの冒頭に載せます。送るのは、説明と同じ今朝の集計に加えて、"
             "直近2週間の主な指標の日ごとの値、あなたのデータで見つかった傾向、取り組み中の実験と提案です。"
             "メモ、細かい時系列、識別子、位置情報は送りません。送った内容と応答は data/llm_log に保存します。")
    if in_container():
        st.caption("NAS では、API キーを scheduler にも渡す必要があります（compose.yaml の OPENAI_API_KEY の行）。")
    if current.get("consent") is not True:
        st.caption("先に上の「AI による説明」を有効にしてください。")
        return
    with st.expander("今朝の送信内容を確認"):
        try:
            st.json(advice.preview(paths))
        except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
            st.caption("今朝のレポートがないため、送信内容を表示できません。")
    try:
        if on:
            if st.button("毎朝の助言を無効にする"):
                advice.set_enabled(paths, False)
                refresh("毎朝の助言を無効にしました。")
            return
        agreed = st.checkbox(f"毎朝、上の内容を {current['base_url']} に自動で送ることに同意する",
                             key="advice_agree")
        if st.button("毎朝の助言を有効にする", disabled=not agreed) and agreed:
            advice.set_enabled(paths, True)
            refresh("毎朝の助言を有効にしました。次の朝のメールから載ります。")
    except (ValueError, OSError):
        st.error("設定を保存できませんでした。")


def routine(paths):
    st.subheader("定期実行")
    if in_container():
        clock, weekly_mode = schedule.loop_settings()
        now = datetime.now(local_zone())
        target = schedule.next_run(now, clock, schedule.last_date(paths.data_dir, now.tzinfo))
        st.text(f"コンテナの scheduler が毎日 {clock:%H:%M}（PHA_DAILY_TIME）に実行します。"
                f"週次レポート {weekly_mode}\n次回の実行予定 {target:%Y-%m-%d %H:%M %Z}")
        st.caption("デスクトップ通知 無効（コンテナ）")
        lines = []
        schedule._last_run(paths.data_dir, lambda *parts: lines.append(" ".join(parts)))
        st.text("\n".join(lines) or "前回の実行記録はありません。")
    else:
        weekly_mode = registration()
    manual_run(weekly_mode)


def registration():
    code, output, _ = schedule.execute(Namespace(action="status"))
    st.text(output)
    if code:
        st.warning("登録状況を確認できません。")
    hour = st.time_input("毎日の実行時刻", time(7, 30), step=60)
    weekly = {"月曜日": "auto", "毎回": "always", "作成しない": "never"}
    option = st.selectbox("週次レポート", list(weekly))
    demo = os.getenv("PHA_DASHBOARD_DEMO") == "1"
    install = st.button("登録・更新", disabled=demo)
    confirmed = st.checkbox("定期実行の登録を解除する")
    if st.button("解除", disabled=demo or not confirmed) or install:
        args = Namespace(action="install" if install else "uninstall",
                         time=hour.strftime("%H:%M"), weekly=weekly[option], dry_run=False)
        code, output, _ = schedule.execute(args)
        if code:
            st.error("登録を変更できません。定期実行のサービスと権限を確認してください。")
        else:
            refresh(output)
    st.write("ダッシュボードを常に起動（家の Wi-Fi から記録）")
    st.caption("同じ Wi-Fi 内でのみ使用してください。macOS で受信許可を求められることがあります。手動起動中の同じポートは登録後に停止してください。")
    for action, label in (("install", "常時起動を登録"), ("uninstall", "常時起動を解除")):
        if st.button(label, disabled=demo):
            code, output, _ = schedule.execute(Namespace(action=action, dashboard=True, dry_run=False))
            if code:
                st.error("常時起動の設定を変更できません。")
            else:
                refresh(output)
    return weekly[option]


def manual_run(weekly_mode):
    from pha import daily

    st.subheader("毎朝の処理を今すぐ実行")
    sync = st.checkbox("同期を含める", True)
    notify = not in_container() and st.checkbox("デスクトップに通知する", True)
    st.caption("上に表示した週次レポートの設定を使います。AI への送信はありません。")
    if st.button("毎朝の処理を今すぐ実行"):
        with st.spinner("毎朝の処理を実行中…"):
            code, lines = daily.execute(Namespace(no_sync=not sync, no_notify=not notify,
                                                  weekly=weekly_mode, dry_run=False))
        refresh("\n".join(line.replace(daily.LOGIN, LOGIN) for line in lines))


def transfer(paths):
    st.subheader("記録の書き出し・読み込み")
    data = StringIO(newline="")
    path = paths.db_dir / DB_FILENAME
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            events.export_events(db, data)
        st.download_button("生活習慣の記録をダウンロード", data.getvalue().encode(), "events.csv", "text/csv")
    upload = st.file_uploader("生活習慣の記録", type="csv")
    if st.button("CSV を読み込む", disabled=upload is None):
        try:
            with closing(ingest.connect(paths)) as db:
                count = events.import_events(db, StringIO(upload.getvalue().decode("utf-8-sig"), newline=""))
            refresh(f"重複を除き {count}件を追加しました。")
        except (OSError, ValueError, csv.Error, sqlite3.Error, OverflowError):
            st.error("読み込みに失敗しました。CSV の形式と内容を確認してください。")


def _size(path):
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def _mb(size):
    return f"{size / 1e9:.1f}GB" if size >= 1e9 else f"{size / 1e6:.0f}MB"


def storage(paths):
    from pha import backfill, daily, fetch

    st.subheader("データの保存")
    state = backfill.load(paths)
    st.text(f"過去の履歴の取り込み　{backfill.summary(state)}\n"
            f"データベース　{_mb(_size(paths.db_dir / DB_FILENAME))}　"
            f"取得した原本（圧縮して保存）　{_mb(_size(paths.raw_dir))}")
    st.caption("初回の同期より前の履歴は、毎朝の処理のあとに数分ずつさかのぼって取り込みます。"
               "90日続けて記録が見つからなければ、その種類は完了とします。"
               "データは削除せずに貯め続けます。")
    if backfill.pending(state) and st.button("過去の履歴を今すぐ数分ぶん取り込む"):
        from pha.operation import Busy, exclusive
        try:
            with st.spinner("過去の履歴を取り込み中…（最長5分）"), exclusive(paths):
                client = fetch.HealthClient(lambda: auth.get_access_token(paths))
                state, _ = backfill.run(paths, local_zone(), client)
            daily._prepare_quality(paths)
            refresh("過去の履歴の取り込み　" + backfill.summary(state))
        except Busy:
            st.warning("同期または毎朝の処理を実行中です。終わってからもう一度押してください。")


def render(paths, available=True):
    if message := st.session_state.pop("notice", None):
        st.text(message)
    for section in [account, ai, email_settings, routine, storage, transfer]:
        if not available and section in (ai, routine, storage):
            continue
        try:
            section(paths)
        except (OSError, ValueError, csv.Error, sqlite3.Error, OverflowError):
            st.error("設定の読み込みまたは処理に失敗しました。")
    st.subheader("保存先とバージョン")
    version = __version__
    if revision := os.getenv("PHA_REVISION"):
        built = os.getenv("PHA_BUILT", "")
        version += f"（{revision[:7]}{'、' + built.replace('T', ' ').rstrip('Z') + ' UTC' if built else ''} 作成）"
    st.text(f"データ　{paths.data_dir}\nレポート　{paths.output_dir / 'reports'}\nバージョン　{version}")
