# プライバシー ポリシー

対象：Personal Health Analytics（以下「本アプリ」）
最終更新：2026年12月20日（家庭内ネットワークでの利用について追記）

## English summary

Personal Health Analytics is a personal, non-commercial tool that runs only on the user's own computer. It reads the user's own data from the Google Health API with read-only access and stores it locally. The developer does not operate any server and does not receive, collect, sell or share any user data. Optional Gmail delivery uses openid and email to identify the verified address and gmail.send to send reports only from the user to themselves. It never reads inbox messages. Data is sent to an artificial intelligence (AI) provider only when the user explicitly enables an optional AI explanation feature, and then only aggregated daily or weekly values are sent to the AI service the user chooses. Home network access is off by default. It requires a secret link and uses unencrypted HTTP (Hypertext Transfer Protocol). Access can be revoked at any time from the Google Account permissions page.

## 1. 本アプリについて

本アプリは、利用者が自分の Fitbit 機器で記録した健康データを、利用者自身のパソコン上で集計・表示するための個人用の道具です。営利目的ではありません。開発者はサーバーを運用しておらず、利用者のデータを受け取ったり、集めたり、販売・共有したりすることはありません。

## 2. Google から取得するデータ

利用者が Google アカウントでサインインして許可した場合に限り、Google Health API から利用者本人のデータを読み取ります。書き込みや削除は行いません。健康データについて許可を求める範囲（スコープ）は次の4つで、いずれも読み取り専用です。

| スコープ | 取得する主なデータ |
|---|---|
| `googlehealth.activity_and_fitness.readonly` | 歩数、距離、活動による消費エネルギー、運動の記録 |
| `googlehealth.health_metrics_and_measurements.readonly` | 心拍数、安静時心拍数、心拍変動、血中酸素飽和度（SpO₂）、呼吸数、皮膚温 |
| `googlehealth.sleep.readonly` | 睡眠の記録と睡眠段階 |
| `googlehealth.profile.readonly` | プロフィール情報（本アプリの現在の機能では取得していません） |

Google API から受け取ったデータの利用と他のアプリへの転送は、[Google API サービスのユーザーデータに関するポリシー](https://developers.google.com/terms/api-services-user-data-policy)（限定的使用の要件を含む）に従います。取得したデータは、利用者本人に集計結果やグラフを表示する目的にだけ使い、広告には使いません。

## 3. 保存場所

取得したデータ、集計結果、レポート、利用者が入力した生活習慣の記録は、利用者のパソコン上の本アプリのフォルダ（既定では `data/` と `output/`）に保存します。保存期間の上限は設けず、本アプリが自動で削除することはありません。サインインに使うトークンもパソコン上（`data/secrets/`）に保存します。メール用に取得したアドレスもトークンと同じ場所に保存します。送信したメールは Gmail にも残ります。手元のファイルを削除しても Gmail のメールは消えません。

家庭内ネットワークでダッシュボードを公開する機能は既定で無効です。有効にすると、同じネットワークの機器からアクセス鍵で保護された健康データと設定を開けます。通信は HTTP（Hypertext Transfer Protocol）で暗号化されないため、鍵や入力内容を第三者に読み取られるおそれがあります。スマホ用のリンクをメールに含める場合、鍵は Gmail にも保存されます。鍵付きリンクを他人に転送しないでください。

## 4. 外部への送信

本アプリが通信する相手は次のとおりです。

- **Google**：サインインと、Google Health API からのデータの取得のため。
- **Gmail（任意）**：メール用の追加サインイン時に `openid` と `email` で本人の確認済みメールアドレスを取得します。`gmail.send` は送信専用で、受信メールは読みません。利用者が有効にした日次・週次レポートや期限のお知らせ、明示的に依頼したテストメールを、利用者のアカウントから本人宛てにだけ送ります。自動送信は既定で無効です。
- **利用者が選んだ AI サービス（任意）**：レポートに AI による説明を付ける機能は、既定では無効です。利用者が送信先を選んで同意し、説明を求めたときにだけ、日次または週次の集計値を送ります。毎朝の助言を別に有効にした場合は、メールを作るときに1日1回、自動で集計値（直近2週間の指標の推移、本人のデータで見つかった傾向、取り組み中の実験と提案を含む）を送ります。測定点ごとの生データ、個人や機器の識別子、位置情報、手入力のメモは送りません。送られたデータは、その AI サービスのプライバシー ポリシーに従って扱われます。手元のパソコンで動く AI を選んだ場合、外部には送信しません。

## 5. データの削除とアクセスの取り消し

- 本アプリのフォルダ内の `data/` と `output/` を削除すると、本アプリが保存したデータはすべて消えます。
- 本アプリへの Google データのアクセスは、[Google アカウントの「サードパーティ製のアプリとサービス」](https://myaccount.google.com/connections)からいつでも取り消せます。

## 6. 変更

本ポリシーを変更するときは、このページを更新し、最終更新日を改めます。

## 7. 問い合わせ

本アプリの開発者（リポジトリの所有者）まで、[GitHub リポジトリ](https://github.com/SoChigusa/personal-health-analytics)を通じてご連絡ください。
