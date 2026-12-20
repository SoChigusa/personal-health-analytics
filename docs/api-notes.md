# Google Health アプリケーションプログラミングインターフェース（API）v4 調査メモ

Google が公開する API の機械可読な仕様書（以下 Discovery 文書。2026年12月17日版）と、Google 公式のコマンドラインツール（以下 CLI。google-health-cli）を照合した。実機での取得は未検証。ベース URL（Uniform Resource Locator）は `https://health.googleapis.com/`。

## 認可とデータ種別の識別子（ID）

OAuth 2.0 の読み取り専用スコープは `https://www.googleapis.com/auth/googlehealth.{分類}.readonly`。次表は Discovery の全13分類。種別との対応は CLI の分類に基づく。操作ごとの許可スコープ一覧だけでは個別の対応を確定できない。

|分類|対象と確認できた種別 ID|
|---|---|
|activity_and_fitness|活動・運動。steps、heart-rate、exercise、distance、active-zone-minutes、altitude、basal-energy-burned、active-energy-burned、vo2-max、heart-rate-variability、activity-level、floors、active-minutes、daily-vo2-max、run-vo2-max、sedentary-period、swim-lengths-data、time-in-heart-rate-zone、total-calories、calories-in-heart-rate-zone|
|health_metrics_and_measurements|健康指標・身体測定。weight、body-fat、height、oxygen-saturation、blood-glucose、core-body-temperature、daily-resting-heart-rate、daily-heart-rate-variability、daily-oxygen-saturation、daily-respiratory-rate、daily-sleep-temperature-derivations、daily-heart-rate-zones、respiratory-rate-sleep-summary|
|sleep|睡眠。sleep|
|ecg|心電図。electrocardiogram|
|irn|不規則な心拍の通知。irregular-rhythm-notification|
|location|運動経路の位置情報|
|logged_symptoms|記録した症状|
|mindfulness|マインドフルネス|
|pregnancy|妊娠|
|profile|プロフィール|
|reproductive_health|生殖に関する健康情報|
|settings|設定|
|sexual_health|性に関する健康情報|

ほかに Discovery で確認できる ID は `menstrual-period`、`moods`、`ovulation-test`、`symptoms`。個別のスコープは未確認。CLI は `hydration-log`、`nutrition-log`、`food`、`food-measurement-unit` を nutrition に分類するが、この版の Discovery に `nutrition.readonly` はない。

### CLI の認可コードフロー

いずれもブラウザで同意を得てオフラインアクセスを要求し、認可コードをトークンに交換する。リダイレクト先の統一資源識別子（URI）と Proof Key for Code Exchange（PKCE）の使用が異なる。

- 対話式は `http://127.0.0.1:{自動割当ポート}/` で応答を受ける。state を検証し、PKCE は使わない。
- 非対話式はクライアント設定の先頭の URI を使い、未設定なら `http://127.0.0.1`。コードまたは転送先全体を貼り付ける。PKCE（S256）を使う。

既定は表の先頭3分類と nutrition、profile の読み取り専用。明示指定もでき、`readonly` プリセットは既定に settings、location、ecg、irn を加える。第一段階の候補は先頭3分類。経路の位置情報は別途扱う。

## 個別データの取得

`users.dataTypes.dataPoints.list` は `GET v4/{+parent}/dataPoints`。必須の parent は `users/{user}/dataTypes/{dataTypesId}`。本人は `me` または数値の Health ユーザー ID。例は `GET /v4/users/me/dataTypes/heart-rate/dataPoints`。残りは任意のクエリパラメータ。

|指定|意味|
|---|---|
|filter|下記の時刻条件。送信時にクエリ値を符号化する|
|pageSize|通常は省略時最大1,440件、上限10,000件。超過分は上限に切り下げる。exercise と sleep は既定・上限とも25件|
|pageToken|前の応答の nextPageToken。ほかの条件を固定し、次のトークンがなくなるまで続ける|
|dataSourceFamily|`users/me/dataSourceFamilies/{種類}`。既定 all-sources、手入力を除く Google・Fitbit 機器は google-wearables、手入力や Health Connect も含む Google 系は google-sources、同一クライアントの書き込みは self-sources。sleep、food、food-measurement-unit では明示指定できない|

応答は JavaScript Object Notation（JSON）形式で `{"dataPoints":[…],"nextPageToken":"…"}`。各要素は DataPoint。仕様上の順序は区間開始時刻の降順。応答原本、要求内容、協定世界時（UTC）での取得時刻をページごとに保存し、欠測はゼロに置換しない。

### 時刻条件と日付境界

パスの `heart-rate`、応答の `heartRate`、条件の `heart_rate` は表記が異なる。Google のフィルタ仕様 AIP-160（API Improvement Proposal 160）に従い、値を二重引用符で囲む。通常は下限を含み上限を含まない。次は各行が独立した例。

```text
heart_rate.sample_time.physical_time >= "2026-12-01T00:00:00Z" AND heart_rate.sample_time.physical_time < "2026-12-02T00:00:00Z"
steps.interval.start_time >= "2026-12-01T00:00:00Z"
exercise.interval.civil_start_time >= "2026-12-01" AND exercise.interval.civil_start_time < "2026-12-02"
sleep.interval.civil_end_time >= "2026-12-01" AND sleep.interval.civil_end_time < "2026-12-02"
daily_heart_rate_variability.date < "2026-12-02"
```

- 絶対時刻は Request for Comments 3339 形式。現地日時は国際標準化機構（ISO）8601 の `YYYY-MM-DD` または `YYYY-MM-DDTHH:mm:ss` で、末尾に Z を付けない。日次は日付だけを使う。
- 測定時点は `sample_time.civil_time`、観測区間は `interval.civil_start_time` でも指定可能。区間開始で抽出すると前日から続く区間は漏れ得る。現地の翌日午前0時は夏時間の切り替えで24時間後とは限らない。
- 通常のセッションは現地開始時刻。睡眠は終了基準で、上例には前夜から続き12月1日に終わる睡眠も入る。`sleep.interval.end_time` も使え、睡眠では OR も可能。心電図は `electrocardiogram.interval.start_time >=` のみ。

## 集計と複数の出所の統合

同じコレクションのパス末尾に次の接尾辞を付ける。対応種別は操作ごとに異なる。

|操作|用途と指定|応答|
|---|---|---|
|POST `:rollUp`|絶対時刻の range を windowSize（最小1秒）で分割。一定時間ごとの心拍数の平均など|rollupDataPoints 配列|
|POST `:dailyRollUp`|現地日時の range を windowSizeDays（既定1日）で分割。現地日ごとの歩数合計など。開始を集計窓に合わせる|rollupDataPoints 配列|
|GET `:reconcile`|複数の出所を一つの時系列に統合。睡眠を出所別に絞る場合にも使う|dataPoints 配列。要素は ReconciledDataPoint で、識別用に dataPointName がある|

集計の範囲は開始を含み終了を除く。heart-rate、total-calories、active-minutes、calories-in-heart-rate-zone は最長14日、ほかは90日。統合時の優先順位は未確認。

## データ点と測定時刻

DataPoint は種別に応じたオブジェクトを一つ持ち、時刻もその中にある。共通の測定時刻や単独の id はない。識別可能な種別のみ name が `users/{user}/dataTypes/{data_type}/dataPoints/{data_point}` となり、末尾はシステム生成。多くの種別では空なので一意キーにできない。

任意の dataSource は platform、recordingMethod、device（manufacturer、displayName、formFactor）、application（packageName、旧 Fitbit の webClientId、Google の googleWebClientId）を持つ。機器固有の製造番号は確認できない。

|表の時刻区分|応答内の表現|
|---|---|
|測定時点|sampleTime（ObservationSampleTime）の physicalTime と utcOffset、出力専用の civilTime|
|観測区間|interval（ObservationTimeInterval）の startTime、endTime と startUtcOffset、endUtcOffset、出力専用の civilStartTime、civilEndTime|
|セッション|interval（SessionTimeInterval）。両端の時刻、オフセット、現地日時は観測区間と同じ構成|
|日次|date（Date）の year、month、day。時刻・オフセットなし|

絶対時刻は google-datetime 形式の文字列、オフセットは google-duration 形式の文字列。両端のオフセットを個別に残す。現地日時 CivilDateTime は date と time の組で、単独では時間帯を特定できない。utcOffset または timeZone を持てる構造体 DateTime とは区別する。

## 第一段階の取得対象

心拍変動（heart rate variability、HRV）の短時間の値は測定時点に付く。計算区間の両端は返却構造にない。経皮的動脈血酸素飽和度（SpO₂）も測定時点と日次を分ける。スコープ欄の「活動」「健康」「睡眠」は冒頭の順に activity_and_fitness、health_metrics_and_measurements、sleep の読み取り専用を指す。int64 は整数を表す文字列、double は倍精度数値。

|対象|種別 ID|スコープ|DataPoint 内のフィールド|主な値・型・単位|時刻|
|---|---|---|---|---|---|
|心拍数|heart-rate|活動|heartRate|beatsPerMinute int64 拍/分|測定時点|
|安静時心拍数|daily-resting-heart-rate|健康|dailyRestingHeartRate|beatsPerMinute int64 拍/分|日次|
|短時間の HRV|heart-rate-variability|活動|heartRateVariability|rootMeanSquareOfSuccessiveDifferencesMilliseconds、standardDeviationMilliseconds とも double ミリ秒|測定時点|
|日次 HRV|daily-heart-rate-variability|健康|dailyHeartRateVariability|averageHeartRateVariabilityMilliseconds、deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds とも double ミリ秒|日次|
|睡眠|sleep|睡眠|sleep|summary.minutesAsleep int64 分、metadata.mainSleep 真偽値|セッション|
|睡眠段階|sleep|睡眠|sleep.stages[]、sleep.shortAwakenings[]|type 列挙文字列（LIGHT、DEEP など）、単位なし|各要素直下の startTime、endTime、startUtcOffset、endUtcOffset|
|歩数|steps|活動|steps|count int64 歩|観測区間|
|距離|distance|活動|distance|millimeters int64 ミリメートル|観測区間|
|運動|exercise|活動|exercise|exerciseType 文字列、activeDuration 持続時間文字列（秒）|セッション|
|SpO₂|oxygen-saturation|健康|oxygenSaturation|percentage double %|測定時点|
|日次 SpO₂|daily-oxygen-saturation|健康|dailyOxygenSaturation|averagePercentage、信頼区間の lowerBoundPercentage、upperBoundPercentage、standardDeviationPercentage は double %|日次|
|呼吸数|daily-respiratory-rate|健康|dailyRespiratoryRate|breathsPerMinute double 回/分|日次|
|睡眠中の呼吸数|respiratory-rate-sleep-summary|健康|respiratoryRateSleepSummary|fullSleepStats、deepSleepStats、lightSleepStats、remSleepStats 内の breathsPerMinute double 回/分|測定時点|
|睡眠時皮膚温|daily-sleep-temperature-derivations|健康|dailySleepTemperatureDerivations|nightlyTemperatureCelsius（夜間平均）、baselineTemperatureCelsius（30日中央値）、relativeNightlyStddev30dCelsius（基準との差の30日標準偏差）は double ℃|日次|
|活動による消費|active-energy-burned|活動|activeEnergyBurned|kcal double キロカロリー|観測区間|
|基礎代謝による消費|basal-energy-burned|活動|basalEnergyBurned|kcal double キロカロリー|観測区間|
|総消費|total-calories|活動|なし。集計結果の totalCalories|kcalSum double キロカロリー|日別集計なら現地日時の開始・終了|
|心拍帯別消費|calories-in-heart-rate-zone|活動|なし。集計結果の caloriesInHeartRateZone|caloriesInHeartRateZones[].kcal double キロカロリー|集計区間|

## 対応表の読み方と未確認事項

- 機械可読表の id はパス用、scope は完全な読み取り専用スコープ、value_field は DataPoint 直下のキー。kind の sample、interval、daily、session は上の測定時点、観測区間、日次、セッションに対応する。filter_time_field は一覧取得用の候補を一つ収録した。source は付録の出典を示す。未確認・非該当は null。
- 44種すべてで一覧取得が可能とは限らない。CLI が集計専用と記す floors、active-minutes、daily-heart-rate-zones、time-in-heart-rate-zone、total-calories、calories-in-heart-rate-zone の一覧用条件は空欄とした。総消費は CLI が日別集計のみを登録する一方、Discovery は両集計の応答に記載している。
- activity-level は DataPoint の説明では日次、ActivityLevel の実体と CLI では区間なので分類・条件を保留した。CLI 未登録の4種の条件も未確認。食品カタログ2種には時刻条件がない。
- Fitbit Air での各種別の提供可否、記録間隔、日次値の帰属日と時間帯、利用契約による差、個別の権限と条件の実際の受理可否は未確認。

## 実データで確認したこと（2026年12月19日、Fitbit Air、8日分）

- 一覧取得で pageSize を省略すると、1ページは50件だった。資料の記述（省略時最大1,440件）と異なる。上限の10,000件を指定すると、心拍数8日分（約28万件）を約40秒で取得できた。
- 心拍数は約2秒間隔で記録されていた。
- 睡眠中の呼吸数（respiratory-rate-sleep-summary）では、全データ点の name が末尾の識別子を欠いた同じ文字列（`…/dataPoints/`）だった。name はデータ点の一意キーに使えない場合がある。
- 運動と睡眠には、識別子付きの一意な name が付いていた。ほかの種別では name がなかった。
- 機器一覧（users.pairedDevices.list）は、活動・健康・睡眠・プロフィールの4つの読み取りスコープでは、権限不足（HTTP 403）で拒否された。必要なスコープは未確認。
- UTC からの時差は、データ点ごとに測定地の値（例：-18000s、-28800s）が入っていた。

### 複数日の一覧取得での欠落（2026年12月20日、実データ17日分で確認）

- 歩数を複数日まとめて一覧取得し、結果が複数ページに分かれると、データ点が欠落した。例えば12月8日分は0件になった。同じ期間でも、pageSize によって返る件数と日ごとの内訳が変わった。
- 1日ずつ取得した歩数の日別合計は、API の日別集計（dailyRollUp）の値と全日で一致した。活動による消費エネルギーも同様に一致した。
- 心拍数は1日分が複数ページ（1ページ最大5,000件）に分かれても欠落はなく、6時間ずつ取得した合計とも一致した。
- このため本アプリは、測定時点と観測区間のデータを1日ずつ取得する。
- 1日ずつ取得した距離の日別合計は、17日中3日で日別集計より0.1〜0.6%多かった。重なる区間を API が集計時に統合している可能性があるが、未確認。

## 付録　出典対応表

|対象|出典|
|---|---|
|ベース、認可、操作と条件|[Discovery](reference/google-health-v4-discovery.json) の baseUrl、auth.oauth2.scopes、users.dataTypes.dataPoints の各操作、ListDataPointsResponse|
|種別 ID と値|同文書 DataPoint.name と各プロパティの説明・参照先、SleepStage、SleepSummary、RespiratoryRateSleepSummaryStatistics。食品2種は下記 CLI の登録表も参照|
|出所・時刻|同文書 DataSource、Device、Application、ObservationSampleTime、ObservationTimeInterval、SessionTimeInterval、CivilDateTime、DateTime、Date|
|集計・統合|同文書 RollUpDataPointsRequest、DailyRollUpDataPointsRequest、RollupDataPoint、DailyRollupDataPoint、TotalCaloriesRollupValue、CaloriesInHeartRateZoneValue、ReconcileDataPointsResponse、ReconciledDataPoint|
|認可フロー・既定値|google-health-cli/pkg/auth/auth.go、google-health-cli/cmd/auth.go|
|種別別スコープ、操作、条件|google-health-cli/pkg/types/registry.go|
|種別ごとの出典|[機械可読の対応表](reference/data-types.json) の source|
