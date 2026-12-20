# Personal Health Analytics

## 1. 概要

Google Fitbit Air などの Fitbit 機器から同期した自分の健康データを、手元のコンピューターで調べるためのコマンドラインアプリです。Google Health API（Application Programming Interface）v4 から履歴を取得し、応答の原本を保存します。そこから測定値を SQLite に取り込み、心拍数や睡眠段階などの生データをブラウザでグラフとして確認できます。

用途は自己観察と生活習慣の振り返りです。診断や治療の判断には使用しないでください。

## 2. 必要なもの

- Python 3.11 以上とブラウザ
- 実データを取得する場合は、Fitbit 機器と同期に使っている Google アカウント、Google Cloud プロジェクト（第4節で作成）

合成データでグラフを試すだけなら、インストール後に `pha demo` を実行できます。Google の設定やサインインは不要です。

## 3. インストール

Git を用意し、このリポジトリを取得します。仮想環境を作るときは **Python 3.11 以上** を使ってください。

### macOS・Linux

```sh
git clone https://github.com/SoChigusa/personal-health-analytics.git personal-health-analytics
cd personal-health-analytics
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pha --help
```

### Windows（PowerShell）

```powershell
git clone https://github.com/SoChigusa/personal-health-analytics.git personal-health-analytics
cd personal-health-analytics
py --version
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
pha --help
```

新しい端末ではリポジトリのルートに移動し、仮想環境を有効にする行を再実行します。

### 保存先

上の手順で編集可能インストールすると、リポジトリ直下の `data/` に設定とデータを、`output/` にグラフなどを保存します。

通常インストール（`python -m pip install .`）では、以下のディレクトリが本文の `data/` に相当し、その直下に `output/` ができます。

| 環境 | 通常インストール時のデータ保存先 |
|---|---|
| macOS | `~/Library/Application Support/pha/` |
| Windows | `%LOCALAPPDATA%\pha\`（未設定なら `%USERPROFILE%\AppData\Local\pha\`） |
| Linux | `$XDG_DATA_HOME/pha/`（未設定なら `~/.local/share/pha/`） |

環境変数 `PHA_DATA_DIR` で設定とデータの保存先を、`PHA_OUTPUT_DIR` で出力先を指定できます。前者だけを変更すると、通常インストールでは出力先も新しい保存先の下に移り、編集可能インストールではリポジトリ直下のままです。サインインから定期実行まで同じ設定を使ってください。

## 4. Google Cloud の準備

1. [Google Cloud コンソール](https://console.cloud.google.com/) でプロジェクトを作成し、そのプロジェクトを選択します。
2. 「API とサービス」の「ライブラリ」で Google Health API を検索し、有効にします。
3. 「Google Auth Platform」で認可の仕組みである OAuth（Open Authorization）2.0 の同意画面を設定します。アプリ名、サポート用メールアドレス、連絡先を入力します。「対象」でユーザーの種類を「外部」、公開ステータスを「テスト」にし、自分の Google アカウントをテストユーザーに追加します。
4. 「データアクセス」で「スコープを追加または削除」を開き、API の列で「Google Health API」を検索して、次の4つの読み取り専用スコープ（アクセスを許可する範囲）にチェックを入れ、「更新」してから保存します。手入力で追加すると、無効なスコープとして拒否されることがあります。

   ```text
   https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly
   https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly
   https://www.googleapis.com/auth/googlehealth.sleep.readonly
   https://www.googleapis.com/auth/googlehealth.profile.readonly
   ```

5. 「クライアント」で OAuth クライアントを作成します。アプリケーションの種類は **「デスクトップ アプリ」** を推奨します。Google の設定手順にならって **「ウェブ アプリケーション」** を選び、承認済みのリダイレクト URI（Uniform Resource Identifier、許可の後にブラウザを転送する先のアドレス）に `https://www.google.com` を登録しても使えます。設定を JSON（JavaScript Object Notation）形式でダウンロードし、次のコマンドで作ったディレクトリに `data/secrets/client_secret.json` というパスで保存します。

   ```sh
   mkdir -p data/secrets
   ```

PowerShell で保存用ディレクトリを作る場合は `New-Item -ItemType Directory -Force data/secrets` を使えます。

## 5. サインイン

```sh
pha auth login
```

デスクトップ アプリ型では手元のブラウザが自動で開きます。テストユーザーに追加したアカウントでアクセスを許可すると、同じコンピューター上で待機しているアプリにブラウザから結果が届き、自動で完了します。ブラウザが起動しなければ、端末に表示されたアドレスを同じコンピューターのブラウザで開けます。転送の待ち時間は既定で300秒です。時間切れになったら、例えば `pha auth login --timeout 600` でやり直せます。

### 貼り付け方式

手元でブラウザを使えない場合は `pha auth login --manual` を実行します。ブラウザの起動失敗だけでは自動で切り替わりません。ウェブ アプリケーション型では `pha auth login` が自動で貼り付け方式に切り替わります。

1. 端末に表示された URL（Uniform Resource Locator）をブラウザで開きます。
2. テストユーザーに追加したアカウントを選び、権限を確認してアクセスを許可します。
3. ブラウザはクライアントに登録したリダイレクト URI に転送されます。デスクトップ アプリの場合は自分のコンピューター上のアドレスで、アプリはそこで接続を待ち受けていないため、ページを開けないと表示されてもそのまま進めます。ウェブ アプリケーションの場合は Google のトップページが表示されます。
4. **転送後のアドレス欄の URL 全体**をコピーし、端末で入力を待っている `pha auth login` に貼り付けて Enter キーを押します。認可コードを含むため、他人に共有しないでください。

`pha auth status` で保存済みトークンの有無、アクセストークンの期限、スコープを確認できます。Google 側での有効性は照会しません。データ取得時にアクセストークンの期限が近づいていれば自動で更新します。

`pha auth logout` は手元のトークンを削除します。Google 側のアクセス許可と取得済みの健康データは残ります。

## 6. データの取得・取り込み・グラフ

サインイン後は通常、次の2つだけで取得、SQLite への取り込み、グラフの作成ができます。表示された `output/<作成日時>/index.html` をブラウザで開いてください。

```sh
pha sync
pha plot
```

### 同期する期間

本稿では、心拍数や睡眠など API が区別するデータの種類を「種別」と呼びます。種別ごとに前回までの取得範囲の一部と新しい期間をまとめて取得し、手元のデータベースを更新することを「差分同期」、前回までと重なる部分を「重複期間」と呼びます。日次値や睡眠の記録が後から確定・修正されることがあるため、直近のデータを取り直します。

初回は実行時刻から既定で30日さかのぼります。2回目以降は、前回成功した取得期間の終了時刻を基準に次の期間を取得します。終了時刻そのものは含みません。

| 種別 | 重複期間 | 今回の終了時刻 |
|---|---|---|
| 測定時点ごとの値（心拍数など）・区間ごとの値（歩数など） | 1日 | 実行時刻 |
| 日次値・セッション（睡眠や運動の各記録） | 3日 | 翌日午前0時 |

日次値とセッションは初回から、さかのぼった日の現地午前0時を開始時刻とします。同期に成功すると、取り直した期間内で今回の取得結果に現れなかった行を SQLite から削除します。ただし、現地時刻で絞り込む種別では、測定地との時差で取得対象から外れる可能性があるため、期間の最初の14時間は削除しません。

```sh
pha sync --dry-run --types heart-rate,sleep,steps --tz Asia/Tokyo
pha sync --full --initial-days 90
```

- `--dry-run` は期間と絞り込み条件だけを表示し、取得や書き込みを行いません。
- `--types` は種別をカンマ区切りで指定します。省略時は14種です。`--tz` は日付の基準となるタイムゾーンです。省略時は環境変数 `TZ`、次に実行環境のタイムゾーンを使います。
- `--initial-days` は初回にさかのぼる日数（1以上）です。`--full` は過去の成功記録を参照せず、初回と同じ条件で取り直します。上の例では90日、日数を省略すると30日です。

`pha status` で種別ごとに、最後に成功した取得期間の終了時刻と最終実行時刻（いずれも協定世界時、UTC）、直近の取得識別子、成否、エラーを確認できます。失敗した種別は前回成功時の終了時刻を保持するので、原因を解消したら `pha sync` を再実行してください。

### 取得と取り込みを別々に行う場合

- `pha fetch` は指定期間の原本を保存します。
- `pha ingest` は取得が完了した未取り込みの原本から、対応する測定項目を取り込みます。変換できなかったデータ点の件数は `skipped` に表示されます。`pha ingest --force` で取り込み済みの原本も再処理できます。
- `pha status` は取得の成功・失敗数、取り込み済みの取得数、種別ごとの行数と最古・最新の日時または日付を表示します。1回の測定に複数の項目があると、行数は測定回数より多くなります。
- `pha plot` は取り込み済みのデータからグラフを作成します。表示された `output/<作成日時>/index.html` をブラウザで開きます。

### 期間と種別を指定する

12月1日から7日までの心拍数・睡眠・歩数に絞る例です。**取得では終了日を含まず、グラフでは終了日を含みます。**

```sh
pha fetch --start 2026-12-01 --end 2026-12-08 --tz Asia/Tokyo --types heart-rate,sleep,steps
pha ingest
pha plot --start 2026-12-01 --end 2026-12-07 --types heart-rate sleep steps
```

| 指定 | `pha fetch` | `pha plot` |
|---|---|---|
| 期間を省略 | 今日を含む7日間 | 全期間 |
| `--days` | 開始日を省略したとき、終了日（既定は明日）から指定日数だけさかのぼる | 実行環境の今日を含む指定日数。日付指定との併用不可 |
| `--start` と `--end` | 開始日午前0時から終了日午前0時の直前まで | 両方を指定。現地日付で両端を含む |
| `--types` | カンマ区切り | 空白区切り。選択肢は `pha plot --help` で確認 |
| `--tz` | 日付の基準となるタイムゾーン。既定は実行環境の設定 | 指定不可。測定時の時差から現地時刻を復元 |

睡眠は現地の起床日を基準にし、グラフでは昼寝を除きます。睡眠段階の推移と段階別の合計時間、心拍数、心拍変動、歩数、日次指標を表示できます。歩数は記録区間ごとの値に加え、区間開始時刻を基準に時間別・日別にも集計します。

### 合成データで試す

```sh
pha demo
```

7日分の合成データとグラフを毎回新しい `output/demo/run-*/` 以下に作成します。実データ用のデータベースとは別に保存されます。端末に表示されたパスをブラウザで開いてください。

### 6時間ごとに差分同期する

まず手動でサインインして `pha sync` の成功を確認します。以下は編集可能インストールの例です。`<ユーザー名>` を含むパスを自分の絶対パスに置き換え、サインインと同じユーザーで登録してください。仮想環境を有効にする操作は不要です。標準出力とエラー出力を `data/sync.log` に追記します。

#### macOS・Linux（cron）

`crontab -e` を開き、該当する環境の1行だけを保存します。毎日0時、6時、12時、18時に実行します。

macOS の例

```cron
0 0,6,12,18 * * * /Users/<ユーザー名>/personal-health-analytics/.venv/bin/pha sync >> /Users/<ユーザー名>/personal-health-analytics/data/sync.log 2>&1
```

Linux の例

```cron
0 0,6,12,18 * * * /home/<ユーザー名>/personal-health-analytics/.venv/bin/pha sync >> /home/<ユーザー名>/personal-health-analytics/data/sync.log 2>&1
```

#### Windows（タスク スケジューラ）

次の内容を `C:\Users\<ユーザー名>\personal-health-analytics\data\sync.cmd` に保存します。

```bat
@echo off
"C:\Users\<ユーザー名>\personal-health-analytics\.venv\Scripts\pha.exe" sync >> "C:\Users\<ユーザー名>\personal-health-analytics\data\sync.log" 2>&1
exit /b %errorlevel%
```

PowerShell で登録し、初回の実行後にログと `pha status` を確認します。

```powershell
schtasks /Create /TN "PersonalHealthSync" /SC HOURLY /MO 6 /ST 00:00 /TR "C:\Users\<ユーザー名>\personal-health-analytics\data\sync.cmd"
```

#### 更新トークンの失効

第4節の「外部・テスト」の設定と4つのスコープでは、アクセストークンの更新に使う更新トークンは発行から **7日** で失効します。定期実行を続けるには、最長でも7日ごとに手動で `pha auth login` をやり直してください。失効後の更新で Google が `invalid_grant` を返すと、例えば次のように表示されます。

```text
heart-rate 失敗 認可が無効です。pha auth login で再ログインしてください。
```

`pha sync` は残りの種別も処理し、1種別でも失敗すると終了コードは `1`、すべて成功すると `0` です。再サインイン後に `pha sync` を実行してください。テスト時の7日制限を避けるため公開ステータスを「本番」にする選択肢もあります。変更前に、利用条件やスコープに応じて Google の審査が必要か確認してください。

## 7. 保存場所と形式

保存先は第3節を参照してください。取得時刻は UTC です。

| パス | 内容 |
|---|---|
| `data/secrets/` | クライアント設定、認可中の一時情報、取得後のトークン |
| `data/raw/<種別>/<取得識別子>/page-0001.json` など | API 応答の内容を加工せず、ページごとに保存した原本 |
| 同じディレクトリの `manifest.json` | 取得条件、各ページのリクエスト URL、取得時刻、応答ステータス、件数、取得全体の成否 |
| `data/raw/_meta/` | 機器一覧の原本と取得記録。SQLite への取り込み対象外 |
| `data/db/health.sqlite3` | 手元で解析するための SQLite データベース |
| `output/` | グラフの一覧と個別ページ、合成データの実行結果 |

### SQLite のテーブル

| テーブル | 内容 |
|---|---|
| `samples` | 心拍数など、測定時点ごとの値 |
| `intervals` | 歩数や距離など、観測区間ごとの値 |
| `daily` | 安静時心拍数など、日付ごとの値 |
| `sessions` | 睡眠・運動の開始と終了、分類、要約など |
| `sleep_stages` | 睡眠段階ごとの開始と終了 |
| `ingested_fetches` | 取り込み済みの取得記録、取り込み時刻、件数 |
| `sync_state` | 種別ごとの同期状態と最後に成功した取得期間の終了時刻など |
| `meta` | データベースの構造のバージョン |

最初の3表は測定項目ごとに1行を使い、値と単位を別々に記録します。

## 8. データの扱い

- **クライアントの秘密情報、トークン、健康データ、グラフを Git に登録しないでください。** 既定の `data/` と `output/` は `.gitignore` で除外されています。保存先を変更した場合は新しい場所も除外対象か確認してください。
- 重複期間の同じデータは、取得のたびに原本として複数回保存します。同期で SQLite の行を削除しても、過去の原本は削除しません。
- 欠測はゼロで埋めません。測定値が欠けている項目は行を作りません。心拍数のグラフでは、測定間隔が既定で15分を超えた場合や時差が変わった場合に線を切ります。
- SQLite には測定時刻を UTC で保存し、API が返した UTC からの時差を別に保持します。区間の開始と終了にはそれぞれの時差を使います。現地時刻を復元できない測定はグラフから除外します。日次値には API が返した日付をそのまま使います。

## 9. 既知の制約と未確認事項

- 第4節の4つのスコープでは、機器一覧（`pha devices`）は権限不足（403）で取得できません。必要な追加権限は未確認です。差分同期に機器一覧は不要です。
- 心拍数の記録間隔などは、[実データで確認したこと](docs/api-notes.md#実データで確認したこと2026年12月19日fitbit-air8日分) を参照してください。API が提供する値には計算済みの指標も含まれ、センサーの生波形や全拍の間隔を取得できるとは限りません。
- 取得途中で失敗した場合、保存済みのページは残りますが、その取得分は取り込まれません。同期の場合は `pha sync` を、個別取得の場合は同じ期間の `pha fetch` を再実行してください。
- 取り込める種別の一部はグラフに対応していません。例えば距離や運動は SQLite で確認できます。複数の機器などから得た重複する区間を統合する処理はないため、歩数の合計を解釈する際は出所を確認してください。

## 10. 開発

仮想環境を有効にし、リポジトリのルートで実行します。テストに実データや Google への接続は不要です。

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
```

## 付録　出典対応表

| 対象 | 参照先 |
|---|---|
| 目的とデータ管理 | [プロジェクト方針](docs/project-brief.md) |
| API の種別と時刻条件 | [調査メモ](docs/api-notes.md)、[種別の対応表](docs/reference/data-types.json) |
| プロジェクト作成と API 有効化 | [Google Health の設定手順](https://developers.google.com/health/setup) |
| 更新トークンの有効期間 | [Google の OAuth 2.0 仕様](https://developers.google.com/identity/protocols/oauth2#expiration) |
| デスクトップ用クライアントと要求する権限 | [認可処理](src/pha/auth.py) |
| インストールと保存先 | [パッケージ設定](pyproject.toml)、[保存先の設定](src/pha/config.py) |
| 同期と状態表示 | [同期](src/pha/sync.py)、[取得](src/pha/fetch.py)、[取り込み](src/pha/ingest.py)、[タイムゾーン](src/pha/resources.py) |
| 公開と審査 | [Google の公開要件](https://developers.google.com/identity/protocols/oauth2/production-readiness/policy-compliance) |
| Windows の定期実行 | [Microsoft の登録手順](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/schtasks-create) |
