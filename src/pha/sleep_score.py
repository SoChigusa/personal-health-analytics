"""Nightly component scores and effective weights (percent)."""

import numpy as np
import pandas as pd

SCORE_VERSION = "sleep-score-v1"
WEIGHTS = {"duration": 35, "continuity": 25, "architecture": 20, "regularity": 20}
CURVES = {
    "tst_min": ([240, 420, 540, 660], [0, 100, 100, 60]),
    "efficiency_pct": ([74, 85], [0, 100]),
    "waso_min": ([20, 51], [100, 0]),
    "long_awakenings": ([1, 4], [100, 0]),
    "deep_pct": ([5, 13], [0, 100]),
    "rem_pct": ([8, 18], [0, 100]),
    "midpoint_sd_min": ([30, 120], [100, 0]),
}


def score_nights(nights_df, regularity_df):
    """Score regularity from UTC midpoint circular SD alone, ignoring offset changes."""
    df = nights_df.merge(
        regularity_df[["sleep_date", "midpoint_sd_min"]], on="sleep_date", how="left"
    )
    out = df[["sleep_date", "flags"]].copy()

    def points(name):
        return np.interp(df[name].astype(float), *CURVES[name])

    sub = ["efficiency_score", "waso_score", "long_awakenings_score"]
    for col, field in zip(sub, ["efficiency_pct", "waso_min", "long_awakenings"]):
        out[col] = points(field)
    components = pd.DataFrame(
        {
            "duration": points("tst_min"),
            "continuity": out[sub].mean(axis=1),
            "architecture": (points("deep_pct") + points("rem_pct")) / 2,
            "regularity": points("midpoint_sd_min"),
        }
    )
    components.loc[~df.stages_ok.fillna(False).astype(bool), "architecture"] = np.nan
    weights = components.notna().mul(pd.Series(WEIGHTS))
    weights = weights.div(weights.sum(axis=1).replace(0, np.nan), axis=0) * 100
    out["score"] = (components * weights).sum(axis=1).where(
        components.duration.notna()
    ) / 100
    out["missing_components"] = [
        list(components.columns[row]) for row in components.isna().to_numpy()
    ]
    out["score_version"] = SCORE_VERSION
    return pd.concat(
        [out, components.add_suffix("_score"), weights.add_suffix("_weight")], axis=1
    )
