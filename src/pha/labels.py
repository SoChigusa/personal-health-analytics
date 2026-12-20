"""測定項目ごとの表示名と表示単位。"""

HR = "heart-rate"
HRV = "heart-rate-variability"
RMSSD = "rootMeanSquareOfSuccessiveDifferencesMilliseconds"
AVG = "averageHeartRateVariabilityMilliseconds"
TEMP = "daily-sleep-temperature-derivations"
RESP = "respiratory-rate-sleep-summary"

STAGE_LABELS = {
    "AWAKE": "覚醒",
    "REM": "レム睡眠",
    "LIGHT": "浅い睡眠",
    "DEEP": "深い睡眠",
}


def stage_label(stage):
    return STAGE_LABELS.get(stage, stage)


LABELS = {
    (HR, "beatsPerMinute"): ("心拍数", "拍/分"),
    (HRV, RMSSD): ("RMSSD", "ms"),
    (HRV, "standardDeviationMilliseconds"): ("心拍変動の標準偏差", "ms"),
    ("oxygen-saturation", "percentage"): ("SpO₂", "%"),
    ("steps", "count"): ("歩数", "歩"),
    ("distance", "millimeters"): ("距離", "mm"),
    ("active-energy-burned", "kcal"): ("活動時消費エネルギー", "kcal"),
    ("daily-resting-heart-rate", "beatsPerMinute"): ("安静時心拍数", "拍/分"),
    ("daily-" + HRV, AVG): ("日次 HRV（平均）", "ms"),
    ("daily-" + HRV, "deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds"): (
        "日次 HRV（深い睡眠中の RMSSD）",
        "ms",
    ),
    ("daily-" + HRV, "nonRemHeartRateBeatsPerMinute"): (
        "ノンレム睡眠中の心拍数",
        "拍/分",
    ),
    ("daily-" + HRV, "entropy"): ("心拍変動のエントロピー", "単位不明"),
    ("daily-oxygen-saturation", "averagePercentage"): ("SpO₂ 日平均", "%"),
    ("daily-oxygen-saturation", "lowerBoundPercentage"): ("SpO₂ 下限", "%"),
    ("daily-oxygen-saturation", "upperBoundPercentage"): ("SpO₂ 上限", "%"),
    ("daily-oxygen-saturation", "standardDeviationPercentage"): ("SpO₂ 標準偏差", "%"),
    ("daily-respiratory-rate", "breathsPerMinute"): ("呼吸数", "回/分"),
    (TEMP, "nightlyTemperatureCelsius"): ("睡眠時皮膚温：夜間値", "℃"),
    (TEMP, "baselineTemperatureCelsius"): ("睡眠時皮膚温：基準値", "℃"),
    (TEMP, "relativeNightlyStddev30dCelsius"): (
        "睡眠時皮膚温の基準値との差の標準偏差（30日間）",
        "℃",
    ),
    **{
        (RESP, f"{phase}SleepStats.breathsPerMinute"): (f"呼吸数（{name}）", "回/分")
        for phase, name in [
            ("full", "睡眠全体"),
            ("deep", STAGE_LABELS["DEEP"]),
            ("light", STAGE_LABELS["LIGHT"]),
            ("rem", STAGE_LABELS["REM"]),
        ]
    },
}

DAILY = {
    "daily-resting-heart-rate": "安静時心拍数",
    "daily-heart-rate-variability": "日次 HRV",
    "daily-oxygen-saturation": "SpO₂（日次）",
    "daily-respiratory-rate": "呼吸数（日次）",
    TEMP: "睡眠時皮膚温",
}
NAMES = {
    **DAILY,
    HR: "心拍数",
    HRV: "心拍変動（測定値）",
    RESP: "睡眠中の呼吸数",
    "oxygen-saturation": "SpO₂（測定値）",
    "sleep": "睡眠",
    "exercise": "運動",
    "steps": "歩数",
    "distance": "距離",
    "active-energy-burned": "活動時消費エネルギー",
}
WEAR_NOTE = "時差が変わった日は 1 日の長さが 24 時間と異なる"
