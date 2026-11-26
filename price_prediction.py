"""
price_prediction.py – Module 1: Crop Price Prediction
=====================================================
Forecasts modal price 1, 3, and 7 days ahead for every crop-mandi series.

Features:
  - Lag prices (1, 3, 7, 14) & rolling mean/std (7, 14) & momentum
  - Calendar seasonality (day of week, month, cyclical year, festivals)
  - Arrivals quantity & weather features from Module 6 (temp, rain, humidity_max)

Models (Naive baseline + Default & Tuned via TimeSeriesSplit GridSearchCV):
  - Naive baseline
  - Ridge Regression
  - Random Forest Regressor
  - Gradient Boosting Regressor

Strictly chronological splits ONLY (no random train/test splitting).
Outputs:
  - results/table_model_comparison.csv
  - results/model_results_all.csv
  - results/table_parameters.csv
  - results/graph_actual_vs_predicted.png
  - results/graph_tuning_before_after.png
  - results/graph_weather_importance.png (via weather.py)
"""
import copy
import time
import warnings

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import GridSearchCV, TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from config import CROPS, RESULTS_DIR
from weather import plot_weather_feature_importance

warnings.filterwarnings("ignore")

HORIZONS = [1, 3, 7]
TEST_RATIO = 0.20

FEATURES = [
    "price", "lag_1", "lag_3", "lag_7", "lag_14",
    "roll7_mean", "roll7_std", "roll14_mean", "roll14_std",
    "momentum_7", "dow", "month", "sin_y", "cos_y", "festival",
    "arrivals", "temp", "rain", "humidity_max", "rain7", "temp7",
]

FESTIVALS = [(1, 14), (3, 25), (10, 2), (10, 24), (11, 15)]


def _add_features(df_series: pd.DataFrame) -> pd.DataFrame:
    """Build strictly historical (non-leaking) price, calendar & weather features."""
    d = df_series.sort_values("date").reset_index(drop=True).copy()
    d["date"] = pd.to_datetime(d["date"])

    for lag in (1, 3, 7, 14):
        d[f"lag_{lag}"] = d["price"].shift(lag)

    for w in (7, 14):
        d[f"roll{w}_mean"] = d["price"].rolling(w).mean().shift(1)
        d[f"roll{w}_std"] = d["price"].rolling(w).std().shift(1)

    d["momentum_7"] = (d["price"] - d["price"].shift(7)).shift(1)
    d["dow"] = d["date"].dt.dayofweek
    d["month"] = d["date"].dt.month
    doy = d["date"].dt.dayofyear
    d["sin_y"] = np.sin(2.0 * np.pi * doy / 365.0)
    d["cos_y"] = np.cos(2.0 * np.pi * doy / 365.0)
    d["festival"] = d["date"].apply(
        lambda dt: 1.0 if any(dt.month == m and abs(dt.day - day) <= 3 for m, day in FESTIVALS) else 0.0
    )

    if "arrivals" not in d.columns:
        d["arrivals"] = 0.0
    else:
        d["arrivals"] = pd.to_numeric(d["arrivals"], errors="coerce").fillna(0.0)

    if "temp" not in d.columns:
        d["temp"] = 25.0
    if "rain" not in d.columns:
        d["rain"] = 0.0
    if "humidity_max" not in d.columns:
        d["humidity_max"] = 60.0

    d["rain7"] = pd.to_numeric(d["rain"], errors="coerce").fillna(0.0).rolling(7, min_periods=1).mean()
    d["temp7"] = pd.to_numeric(d["temp"], errors="coerce").fillna(25.0).rolling(7, min_periods=1).mean()
    return d


def _calc_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    rmse = float(np.sqrt(mean_squared_error(yt, yp)))
    mae = float(mean_absolute_error(yt, yp))
    valid = np.abs(yt) > 1e-6
    mape = float(np.mean(np.abs((yt[valid] - yp[valid]) / yt[valid])) * 100.0) if valid.any() else 0.0
    r2 = float(r2_score(yt, yp)) if len(yt) >= 2 and np.std(yt) > 1e-9 else 0.0
    return {
        "RMSE": round(rmse, 3),
        "MAE": round(mae, 3),
        "R2": round(r2, 3),
        "MAPE": round(mape, 2),
    }


def _model_zoo() -> dict:
    return {
        "Ridge": (
            make_pipeline(StandardScaler(), Ridge(alpha=1.0)),
            {"ridge__alpha": [0.1, 1.0, 10.0, 100.0]},
        ),
        "RandomForest": (
            RandomForestRegressor(n_estimators=80, random_state=42, n_jobs=-1),
            {"max_depth": [6, 12, None], "min_samples_leaf": [2, 5]},
        ),
        "GradientBoosting": (
            GradientBoostingRegressor(n_estimators=80, random_state=42),
            {"learning_rate": [0.05, 0.1], "max_depth": [3, 4]},
        ),
    }


def _train_one_horizon(df_s: pd.DataFrame, crop: str, mandi: str, horizon: int):
    """Train & evaluate Naive, Ridge, RandomForest, GradientBoosting chronologically."""
    d_feat = _add_features(df_s)
    d_feat["target"] = d_feat["price"].shift(-horizon)
    feat_cols = [c for c in FEATURES if c in d_feat.columns]
    d = d_feat.dropna(subset=["target"] + feat_cols).reset_index(drop=True)

    if len(d) < 40:
        return [], None, None, []

    split = max(25, int(len(d) * (1.0 - TEST_RATIO)))
    if len(d) - split < 10:
        split = len(d) - 10

    tr = d.iloc[:split]
    te = d.iloc[split:]
    X_tr, y_tr = tr[feat_cols].values, tr["target"].values
    X_te, y_te = te[feat_cols].values, te["target"].values
    X_all, y_all = d[feat_cols].values, d["target"].values

    key = f"{crop}-{mandi}"
    rows = []
    imp_rows = []
    best_rmse = np.inf
    best_model_name = "Naive"
    best_estimator = None
    best_test_preds = te["price"].values

    # 1. Naive persistence baseline
    naive_pred = te["price"].values
    rows.append({
        "key": key, "crop": crop, "mandi": mandi, "horizon": horizon,
        "model": "Naive", "stage": "baseline",
        **_calc_metrics(y_te, naive_pred),
        "best_params": "-", "fit_sec": 0.0,
    })

    # Number of TimeSeriesSplit folds bounded by training set size
    n_splits = min(3, max(2, len(X_tr) // 40))
    tscv = TimeSeriesSplit(n_splits=n_splits)

    for model_name, (estimator, grid) in _model_zoo().items():
        # Default model
        t0 = time.time()
        default_est = copy.deepcopy(estimator)
        default_est.fit(X_tr, y_tr)
        def_pred = default_est.predict(X_te)
        def_m = _calc_metrics(y_te, def_pred)
        rows.append({
            "key": key, "crop": crop, "mandi": mandi, "horizon": horizon,
            "model": model_name, "stage": "default",
            **def_m,
            "best_params": "default", "fit_sec": round(time.time() - t0, 2),
        })

        # Tuned model via chronological TimeSeriesSplit GridSearchCV
        t0 = time.time()
        gs = GridSearchCV(
            copy.deepcopy(estimator),
            grid,
            cv=tscv,
            scoring="neg_root_mean_squared_error",
            n_jobs=-1,
        )
        gs.fit(X_tr, y_tr)
        tuned_pred = gs.predict(X_te)
        tuned_m = _calc_metrics(y_te, tuned_pred)
        rows.append({
            "key": key, "crop": crop, "mandi": mandi, "horizon": horizon,
            "model": model_name, "stage": "tuned",
            **tuned_m,
            "best_params": str(gs.best_params_), "fit_sec": round(time.time() - t0, 2),
        })

        if tuned_m["RMSE"] < best_rmse:
            best_rmse = tuned_m["RMSE"]
            best_model_name = model_name
            best_estimator = gs.best_estimator_
            best_test_preds = tuned_pred

        # Record feature importance from tuned tree models for horizon 3
        if horizon == 3 and hasattr(gs.best_estimator_, "feature_importances_"):
            for fname, score in zip(feat_cols, gs.best_estimator_.feature_importances_):
                imp_rows.append({"feature": fname, "importance": float(score), "model": model_name})

    # Refit winning estimator on all labeled rows for forward live prediction
    if best_estimator is not None:
        live_model = copy.deepcopy(best_estimator)
        live_model.fit(X_all, y_all)
    else:
        live_model = None

    latest_feat = d_feat.iloc[[-1]][feat_cols]
    if live_model is not None and not latest_feat.isna().any().any():
        live_pred = float(live_model.predict(latest_feat.values)[0])
        crop_cfg = CROPS.get(crop, {})
        floor_p = crop_cfg.get("msp") or crop_cfg.get("min_price", 100.0)
        ceil_p = crop_cfg.get("max_price", 20000.0)
        live_pred = float(np.clip(live_pred, floor_p * 0.7, ceil_p * 1.15))
    else:
        live_pred = float(df_s["price"].iloc[-1])

    test_bundle = {
        "crop": crop,
        "mandi": mandi,
        "model": best_model_name,
        "dates": te["date"].values,
        "actual": y_te,
        "pred": np.asarray(best_test_preds, dtype=float),
    }
    return rows, round(live_pred, 2), test_bundle, imp_rows


def _plot_actual_vs_predicted(test_store: dict) -> None:
    if not test_store:
        return
    crops_seen = list(dict.fromkeys(c for c, _ in test_store.keys()))[:4]
    if not crops_seen:
        return

    fig, axes = plt.subplots(2, 2, figsize=(14, 8))
    fig.suptitle("Module 1: Actual vs Predicted Crop Prices (3-Day Forecast, Test Split)", fontsize=13, fontweight="bold")
    for ax, crop in zip(axes.flat, crops_seen):
        # Prefer Delhi or first available mandi for this crop
        pick = next(((c, m) for (c, m) in test_store if c == crop and m == "Delhi"), None)
        if not pick:
            pick = next(((c, m) for (c, m) in test_store if c == crop), None)
        if not pick:
            ax.set_visible(False)
            continue
        b = test_store[pick]
        dts = pd.to_datetime(b["dates"])[-120:]
        act = b["actual"][-120:]
        prd = b["pred"][-120:]
        ax.plot(dts, act, label="Actual", color="#1565c0", linewidth=1.6)
        ax.plot(dts, prd, label=f"Predicted ({b['model']})", color="#e64a19", linewidth=1.4, linestyle="--")
        ax.set_title(f"{pick[0]} – {pick[1]}", fontsize=11, fontweight="bold")
        ax.set_ylabel("Price (Rs/qtl)")
        ax.legend(fontsize=8)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y"))
        ax.tick_params(axis="x", rotation=25, labelsize=8)

    for ax in axes.flat[len(crops_seen):]:
        ax.set_visible(False)

    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "graph_actual_vs_predicted.png", dpi=130, bbox_inches="tight")
    plt.close()
    print("  Saved graph_actual_vs_predicted.png")


def _plot_tuning_before_after(summary_df: pd.DataFrame) -> None:
    sub = summary_df[summary_df["stage"].isin(["default", "tuned"])]
    if sub.empty:
        return
    piv = sub.pivot(index="model", columns="stage", values="RMSE")
    cols = [c for c in ("default", "tuned") if c in piv.columns]
    if not cols:
        return
    piv = piv[cols]
    ax = piv.plot(kind="bar", figsize=(9, 5), color=["#b0bec5", "#2e7d32"], edgecolor="white")
    ax.set_ylabel("Mean RMSE (Rs/qtl)  ↓ lower is better", fontsize=11)
    ax.set_title("Model Tuning: Default vs Tuned (TimeSeriesSplit)", fontsize=13, fontweight="bold")
    ax.set_xlabel("")
    plt.xticks(rotation=0, fontsize=10)
    plt.legend([c.title() for c in cols], fontsize=10)
    for patch in ax.patches:
        h = patch.get_height()
        ax.annotate(f"{h:.1f}", (patch.get_x() + patch.get_width() / 2.0, h),
                    ha="center", va="bottom", fontsize=9)
    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "graph_tuning_before_after.png", dpi=130, bbox_inches="tight")
    plt.close()
    print("  Saved graph_tuning_before_after.png")


def _plot_price_trends_and_distribution(df: pd.DataFrame) -> None:
    """Keep price trends and mandi boxplot charts refreshed from current data."""
    if df.empty:
        return
    d2 = df.copy()
    d2["date"] = pd.to_datetime(d2["date"])
    d2["month"] = d2["date"].dt.to_period("M")
    monthly = d2.groupby(["month", "crop"])["price"].mean().reset_index()
    monthly["month_dt"] = monthly["month"].dt.to_timestamp()

    crops = list(CROPS.keys())
    colors = ["#1565c0", "#2e7d32", "#e64a19", "#6a1b9a"]
    fig, axes = plt.subplots(2, 2, figsize=(13, 8))
    for crop, ax, col in zip(crops, axes.flat, colors):
        sub = monthly[monthly["crop"] == crop]
        ax.plot(sub["month_dt"], sub["price"], color=col, lw=1.8)
        ax.fill_between(sub["month_dt"], sub["price"], alpha=0.1, color=col)
        ax.set_title(crop, fontsize=11, fontweight="bold")
        ax.set_ylabel("Rs/quintal")
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b'%y"))
        ax.tick_params(axis="x", rotation=25, labelsize=8)
    plt.suptitle("Monthly Average Mandi Prices by Crop", fontsize=13, fontweight="bold")
    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "graph_price_trends.png", dpi=130, bbox_inches="tight")
    plt.close()

    fig, axes = plt.subplots(2, 2, figsize=(13, 8))
    for crop, ax in zip(crops, axes.flat):
        sub = d2[d2["crop"] == crop]
        mandis_list = sorted(sub["mandi"].unique())
        data = [sub[sub["mandi"] == m]["price"].values for m in mandis_list]
        if data:
            bp = ax.boxplot(data, patch_artist=True)
            for patch, c in zip(bp["boxes"], plt.cm.Set2(np.linspace(0, 1, len(mandis_list)))):
                patch.set_facecolor(c)
            ax.set_xticklabels(mandis_list, rotation=35, ha="right", fontsize=8)
        ax.set_title(crop, fontsize=10, fontweight="bold")
        ax.set_ylabel("Rs/quintal")
    plt.suptitle("Price Distribution Across Buy & Sell Mandis", fontsize=13, fontweight="bold")
    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "graph_mandi_comparison.png", dpi=130, bbox_inches="tight")
    plt.close()


def run_price_prediction(df: pd.DataFrame, return_backtest: bool = False):
    """
    Module 1 entry point: Crop Price Prediction.
    Trains Naive, Ridge, RandomForest & GradientBoosting (default + tuned) for 1, 3, and 7 days
    across every crop-mandi series using strictly chronological validation.
    """
    print("\n[1] Crop Price Prediction (Horizons: 1, 3, 7 days)...")
    all_rows = []
    prediction_rows = []
    test_store = {}
    imp_rows = []

    crops = [c for c in CROPS if c in df["crop"].unique()] or sorted(df["crop"].unique())
    mandis = sorted(df["mandi"].unique())

    for crop in crops:
        for mandi in mandis:
            df_s = df[(df["crop"] == crop) & (df["mandi"] == mandi)].sort_values("date").copy()
            if df_s.empty:
                continue

            current_price = round(float(df_s["price"].iloc[-1]), 2)
            last_date = pd.Timestamp(df_s["date"].max()).strftime("%Y-%m-%d")
            forecasts = {}
            best_m3 = "Ridge"

            for h in HORIZONS:
                rows, live_pred, bundle, hi_rows = _train_one_horizon(df_s, crop, mandi, h)
                if not rows:
                    forecasts[h] = current_price
                    continue
                all_rows.extend(rows)
                imp_rows.extend(hi_rows)
                forecasts[h] = live_pred if live_pred is not None else current_price
                if h == 3 and bundle is not None:
                    test_store[(crop, mandi)] = bundle
                    best_m3 = bundle["model"]

            prediction_rows.append({
                "crop": crop,
                "mandi": mandi,
                "data_date": last_date,
                "current_price": current_price,
                "forecast_1d": forecasts.get(1, current_price),
                "forecast_3d": forecasts.get(3, current_price),
                "forecast_7d": forecasts.get(7, current_price),
                "best_model_3d": best_m3,
            })
            print(f"  ✓ {crop:7s} @ {mandi:10s} | Now={current_price:.1f} | 1d={forecasts.get(1):.1f} | 3d={forecasts.get(3):.1f} | 7d={forecasts.get(7):.1f} ({best_m3})")

    res_df = pd.DataFrame(all_rows)
    if not res_df.empty:
        res_df.to_csv(RESULTS_DIR / "model_results_all.csv", index=False)

        # Summary averaged across series (compatible with dashboard.py & chat_engine.py)
        summary = (
            res_df.groupby(["model", "stage"], as_index=False)[["RMSE", "MAE", "R2", "MAPE"]]
            .mean()
            .round(3)
        )
        summary.to_csv(RESULTS_DIR / "table_model_comparison.csv", index=False)

        by_h = (
            res_df.groupby(["horizon", "model", "stage"], as_index=False)[["RMSE", "MAE", "R2", "MAPE"]]
            .mean()
            .round(3)
        )
        by_h.to_csv(RESULTS_DIR / "table_model_comparison_by_horizon.csv", index=False)

        params_df = res_df[res_df["stage"] == "tuned"][
            ["key", "horizon", "model", "best_params", "RMSE", "MAE", "R2", "MAPE", "fit_sec"]
        ]
        params_df.to_csv(RESULTS_DIR / "table_parameters.csv", index=False)
        print("  Saved model_results_all.csv, table_model_comparison.csv, table_parameters.csv")

        _plot_tuning_before_after(summary)

    _plot_actual_vs_predicted(test_store)
    _plot_price_trends_and_distribution(df)

    if imp_rows:
        plot_weather_feature_importance(pd.DataFrame(imp_rows))

    predictions_df = pd.DataFrame(prediction_rows)
    if return_backtest:
        return predictions_df, test_store
    return predictions_df
