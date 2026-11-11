"""
An AI-Based Multi-Model Architecture for Real-Time, Parameter-Optimized
Crop Arbitrage and Post-Harvest Economics

Run:  python main.py
Output: results/ folder (tables, graphs, summary)

Pipeline (5 stages):
  1. Data        -> synthetic mandi prices + weather (or your real CSV, see USE_REAL_CSV)
  2. Features    -> lags, rolling means, seasonality, weather
  3. Multi-model -> Ridge, RandomForest, GradientBoosting (price forecast, H days ahead)
  4. Optimization-> GridSearchCV with TimeSeriesSplit (before vs after tuning)
  5. Arbitrage   -> profit formula with transport + storage + spoilage, best mandi pick
"""
import os
import time
import warnings
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from sklearn.linear_model import Ridge
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.model_selection import GridSearchCV, TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

warnings.filterwarnings("ignore")
RNG = np.random.default_rng(42)
OUT = "results"
os.makedirs(OUT, exist_ok=True)

# ------------------------------------------------------------------ CONFIG
HORIZON = 3                      # forecast price H days ahead
SOURCE_MANDI = "Amritsar"        # where farmer/trader buys
DEST_MANDIS = {                  # distance (km) from source
    "Delhi": 450, "Chandigarh": 230, "Jaipur": 640,
}
CROPS = {
    # base price Rs/quintal, seasonal amplitude, volatility,
    # spoilage fraction per day, storage cost Rs/quintal/day
    "Tomato": dict(base=1800, amp=700, vol=90, spoil=0.020, store=6.0),
    "Onion":  dict(base=1600, amp=500, vol=60, spoil=0.006, store=3.0),
    "Potato": dict(base=1200, amp=300, vol=35, spoil=0.003, store=2.0),
}
TRANSPORT_RS_PER_QTL_KM = 0.25   # truck cost (~Rs 2.5/tonne/km)
USE_REAL_CSV = False             # True -> read real_prices.csv (see README)
REAL_CSV = "real_prices.csv"     # columns: date,crop,mandi,price,rain,temp


# ------------------------------------------------------------------ 1. DATA
def make_synthetic():
    dates = pd.date_range("2023-01-01", "2025-12-31", freq="D")
    n = len(dates)
    t = np.arange(n)
    rain = np.clip(RNG.gamma(1.2, 4, n) * (1 + np.sin(2 * np.pi * (t - 160) / 365)), 0, 80)
    temp = 25 + 10 * np.sin(2 * np.pi * (t - 100) / 365) + RNG.normal(0, 2, n)
    rows = []
    for crop, p in CROPS.items():
        shock = np.cumsum(RNG.normal(0, p["vol"] * 0.25, n))
        shock -= pd.Series(shock).rolling(60, min_periods=1).mean().values   # mean-revert
        season = p["amp"] * np.sin(2 * np.pi * (t - 120) / 365)
        weather = 4.0 * pd.Series(rain).rolling(7, min_periods=1).mean().values
        common = p["base"] + season + shock + weather + 0.15 * t
        for mandi in [SOURCE_MANDI] + list(DEST_MANDIS):
            offset = {"Amritsar": -0.07, "Delhi": 0.08, "Chandigarh": 0.03, "Jaipur": 0.10}[mandi]
            # mandi-specific local supply/demand shock (makes best mandi change over time)
            local = np.cumsum(RNG.normal(0, 1, n))
            local -= pd.Series(local).rolling(45, min_periods=1).mean().values
            local = 0.045 * p["base"] * local / (np.std(local) + 1e-9)
            price = common * (1 + offset) + local + RNG.normal(0, p["vol"], n)
            for i in range(n):
                rows.append((dates[i], crop, mandi, max(price[i], 100), rain[i], temp[i]))
    return pd.DataFrame(rows, columns=["date", "crop", "mandi", "price", "rain", "temp"])


def load_data():
    if USE_REAL_CSV:
        return pd.read_csv(REAL_CSV, parse_dates=["date"])
    return make_synthetic()


# ------------------------------------------------------------------ 2. FEATURES
def build_features(df_series):
    d = df_series.sort_values("date").reset_index(drop=True).copy()
    for lag in (1, 2, 3, 7, 14):
        d[f"lag_{lag}"] = d["price"].shift(lag)
    d["roll7"] = d["price"].rolling(7).mean().shift(1)
    d["roll14"] = d["price"].rolling(14).mean().shift(1)
    d["roll7_std"] = d["price"].rolling(7).std().shift(1)
    d["rain7"] = d["rain"].rolling(7).mean().shift(1)
    d["temp"] = d["temp"].shift(1)
    d["dow"] = d["date"].dt.dayofweek
    doy = d["date"].dt.dayofyear
    d["sin_y"] = np.sin(2 * np.pi * doy / 365)
    d["cos_y"] = np.cos(2 * np.pi * doy / 365)
    d["target"] = d["price"].shift(-HORIZON)     # price H days later
    return d.dropna().reset_index(drop=True)


FEATURES = ["price", "lag_1", "lag_2", "lag_3", "lag_7", "lag_14", "roll7", "roll14",
            "roll7_std", "rain7", "temp", "dow", "sin_y", "cos_y"]


# ------------------------------------------------------------------ 3/4. MODELS + TUNING
def model_zoo():
    """name -> (default model, param grid for optimization)"""
    return {
        "Ridge": (
            make_pipeline(StandardScaler(), Ridge(alpha=1.0)),
            {"ridge__alpha": [0.01, 0.1, 1, 10, 100]},
        ),
        "RandomForest": (
            RandomForestRegressor(n_estimators=50, random_state=0, n_jobs=-1),
            {"n_estimators": [100, 200], "max_depth": [6, 12, None], "min_samples_leaf": [1, 5]},
        ),
        "GradientBoosting": (
            GradientBoostingRegressor(random_state=0),
            {"n_estimators": [100, 200], "learning_rate": [0.03, 0.1], "max_depth": [2, 3]},
        ),
    }


def metrics(y, p):
    return dict(RMSE=np.sqrt(mean_squared_error(y, p)), MAE=mean_absolute_error(y, p), R2=r2_score(y, p))


def run_models(feat, key):
    split = int(len(feat) * 0.8)                         # time-based split, no shuffling
    tr, te = feat.iloc[:split], feat.iloc[split:]
    Xtr, ytr, Xte, yte = tr[FEATURES], tr["target"], te[FEATURES], te["target"]
    rows, tuned_models, tuned_preds = [], {}, {}
    # naive baseline: price will stay same
    rows.append(dict(key=key, model="Naive (today=future)", stage="baseline", **metrics(yte, te["price"]),
                     best_params="-", fit_sec=0))
    for name, (model, grid) in model_zoo().items():
        t0 = time.time()
        model.fit(Xtr, ytr)
        rows.append(dict(key=key, model=name, stage="default", **metrics(yte, model.predict(Xte)),
                         best_params="default", fit_sec=round(time.time() - t0, 2)))
        t0 = time.time()
        gs = GridSearchCV(model, grid, cv=TimeSeriesSplit(4),
                          scoring="neg_root_mean_squared_error", n_jobs=-1)
        gs.fit(Xtr, ytr)
        pred = gs.predict(Xte)
        rows.append(dict(key=key, model=name, stage="tuned", **metrics(yte, pred),
                         best_params=str(gs.best_params_), fit_sec=round(time.time() - t0, 2)))
        tuned_models[name], tuned_preds[name] = gs.best_estimator_, pred
    return rows, tuned_models, tuned_preds, tr, te


# ------------------------------------------------------------------ 5. ARBITRAGE
def arbitrage_profit(buy_price, sell_price, distance_km, crop, days_held):
    """
    Net profit per quintal
      = (sell - buy) - transport - storage - spoilage_loss
    transport = distance * Rs/qtl/km ;  storage = store_cost * days
    spoilage_loss = sell_price * spoil_rate * days
    """
    p = CROPS[crop]
    transport = distance_km * TRANSPORT_RS_PER_QTL_KM
    storage = p["store"] * days_held
    spoilage = sell_price * p["spoil"] * days_held
    return (sell_price - buy_price) - transport - storage - spoilage


def main():
    t_start = time.time()
    print("[1/5] Loading data ...")
    df = load_data()
    df.to_csv(f"{OUT}/dataset_used.csv", index=False)
    print(f"      rows={len(df):,}  crops={df.crop.nunique()}  mandis={df.mandi.nunique()}  "
          f"{df.date.min().date()} -> {df.date.max().date()}")

    print("[2-4/5] Features + multi-model training + parameter tuning (takes a few minutes) ...")
    all_rows, best_store = [], {}
    for crop in CROPS:
        for mandi in DEST_MANDIS:
            key = f"{crop}-{mandi}"
            s = df[(df.crop == crop) & (df.mandi == mandi)]
            feat = build_features(s)
            rows, models, preds, tr, te = run_models(feat, key)
            all_rows += rows
            tuned = [r for r in rows if r["stage"] == "tuned"]
            best = min(tuned, key=lambda r: r["RMSE"])["model"]
            best_store[key] = dict(model=models[best], name=best, test=te, pred=preds[best], feat=feat)
            print(f"      {key:20s} best tuned model: {best}")

    res = pd.DataFrame(all_rows)
    res.to_csv(f"{OUT}/model_results_all.csv", index=False)

    # Table: averaged metrics per model & stage
    summary = (res.groupby(["model", "stage"])[["RMSE", "MAE", "R2"]].mean().round(3).reset_index())
    summary.to_csv(f"{OUT}/table_model_comparison.csv", index=False)
    print("\n=== Model comparison (avg over 9 crop-mandi series) ===")
    print(summary.to_string(index=False))

    # Table: parameters used
    params = res[res.stage == "tuned"][["key", "model", "best_params", "RMSE", "MAE", "R2", "fit_sec"]]
    params.to_csv(f"{OUT}/table_parameters.csv", index=False)

    # Graph 1: before vs after tuning
    piv = summary[summary.stage != "baseline"].pivot(index="model", columns="stage", values="RMSE")
    piv = piv[["default", "tuned"]]
    ax = piv.plot(kind="bar", figsize=(7, 4.5), color=["#999", "#2a7"])
    ax.set_ylabel("RMSE (Rs/quintal)  lower = better")
    ax.set_title("Parameter optimization: default vs tuned")
    plt.xticks(rotation=0); plt.tight_layout()
    plt.savefig(f"{OUT}/graph_tuning_before_after.png", dpi=150); plt.close()

    # Graph 2: actual vs predicted example
    k = "Tomato-Delhi"
    b = best_store[k]
    plt.figure(figsize=(10, 4.5))
    plt.plot(b["test"]["date"].values, b["test"]["target"].values, label="Actual", lw=1.5)
    plt.plot(b["test"]["date"].values, b["pred"], label=f"Predicted ({b['name']})", lw=1.2)
    plt.title(f"{k}: price {HORIZON} days ahead (test period)")
    plt.ylabel("Rs/quintal"); plt.legend(); plt.tight_layout()
    plt.savefig(f"{OUT}/graph_actual_vs_predicted.png", dpi=150); plt.close()

    # Graph 3: feature importance (tree model if available)
    for name in ("GradientBoosting", "RandomForest"):
        m = best_store[k]["model"]
        if hasattr(m, "feature_importances_"):
            imp = pd.Series(m.feature_importances_, index=FEATURES).sort_values()
            imp.plot(kind="barh", figsize=(7, 5), color="#37a")
            plt.title(f"Feature importance ({best_store[k]['name']}) - {k}")
            plt.tight_layout(); plt.savefig(f"{OUT}/graph_feature_importance.png", dpi=150); plt.close()
            break

    print("\n[5/5] Arbitrage engine + backtest ...")
    # Backtest: every test day, per crop, compare strategies
    log = []
    for crop in CROPS:
        src = df[(df.crop == crop) & (df.mandi == SOURCE_MANDI)].set_index("date")["price"]
        dates = best_store[f"{crop}-Delhi"]["test"]["date"]
        for i, d in enumerate(dates):
            if d not in src.index:
                continue
            buy = src.loc[d]
            options = {}
            for mandi, km in DEST_MANDIS.items():
                b = best_store[f"{crop}-{mandi}"]
                f_price = b["pred"][i]                       # AI forecast
                true_price = b["test"]["target"].iloc[i]     # what really happened
                days = HORIZON + int(np.ceil(km / 400))      # hold + transit
                options[mandi] = dict(
                    pred_profit=arbitrage_profit(buy, f_price, km, crop, days),
                    real_profit=arbitrage_profit(buy, true_price, km, crop, days))
            ai_pick = max(options, key=lambda m: options[m]["pred_profit"])
            oracle = max(options, key=lambda m: options[m]["real_profit"])
            log.append(dict(date=d, crop=crop, ai_pick=ai_pick, oracle_pick=oracle,
                            profit_ai=options[ai_pick]["real_profit"],
                            profit_always_delhi=options["Delhi"]["real_profit"],
                            profit_random=np.mean([o["real_profit"] for o in options.values()]),
                            profit_oracle=options[oracle]["real_profit"]))
    bt = pd.DataFrame(log)
    bt.to_csv(f"{OUT}/arbitrage_backtest_daily.csv", index=False)
    bsum = bt.groupby("crop")[["profit_ai", "profit_always_delhi", "profit_random", "profit_oracle"]].mean().round(1)
    bsum.loc["ALL"] = bt[["profit_ai", "profit_always_delhi", "profit_random", "profit_oracle"]].mean().round(1)
    bsum["pick_accuracy_%"] = [round((bt[bt.crop == c].ai_pick == bt[bt.crop == c].oracle_pick).mean() * 100, 1)
                               for c in CROPS] + [round((bt.ai_pick == bt.oracle_pick).mean() * 100, 1)]
    bsum.to_csv(f"{OUT}/table_arbitrage_backtest.csv")
    print("=== Avg net profit per quintal (Rs) on test period ===")
    print(bsum.to_string())

    bsum.drop(columns="pick_accuracy_%").plot(kind="bar", figsize=(9, 4.8))
    plt.ylabel("Avg net profit (Rs/quintal)"); plt.title("Arbitrage strategies: AI vs baselines")
    plt.xticks(rotation=0); plt.tight_layout()
    plt.savefig(f"{OUT}/graph_arbitrage_profit.png", dpi=150); plt.close()

    # Latest live-style recommendation (last day of data)
    rec = []
    for crop in CROPS:
        src = df[(df.crop == crop) & (df.mandi == SOURCE_MANDI)].sort_values("date")
        buy = src.price.iloc[-1]
        best_row = None
        for mandi, km in DEST_MANDIS.items():
            b = best_store[f"{crop}-{mandi}"]
            last = b["feat"].iloc[[-1]][FEATURES]
            f_price = float(b["model"].predict(last)[0])
            days = HORIZON + int(np.ceil(km / 400))
            pr = arbitrage_profit(buy, f_price, km, crop, days)
            rec.append(dict(crop=crop, buy_at=SOURCE_MANDI, buy_price=round(buy, 1), sell_at=mandi,
                            forecast_price=round(f_price, 1), distance_km=km, net_profit_per_qtl=round(pr, 1)))
    rec = pd.DataFrame(rec).sort_values(["crop", "net_profit_per_qtl"], ascending=[True, False])
    rec["recommended"] = rec.groupby("crop")["net_profit_per_qtl"].transform(lambda x: x == x.max())
    rec.to_csv(f"{OUT}/arbitrage_recommendation_latest.csv", index=False)
    print("\n=== Latest recommendation ===")
    print(rec.to_string(index=False))

    # Progress/summary text for the PPT
    tuned_best = summary[summary.stage == "tuned"].sort_values("RMSE").iloc[0]
    naive = summary[summary.stage == "baseline"].iloc[0]
    txt = f"""PROGRESS SUMMARY (for Thursday)
Implemented : data pipeline, feature engineering, 3 ML models (Ridge, RandomForest, GradientBoosting),
              GridSearchCV parameter optimization, arbitrage profit engine, backtest.
Best model  : {tuned_best.model} (tuned) RMSE={tuned_best.RMSE}, MAE={tuned_best.MAE}, R2={tuned_best.R2}
Naive base  : RMSE={naive.RMSE}, MAE={naive.MAE}, R2={naive.R2}
Backtest    : AI strategy avg profit Rs {bsum.loc['ALL','profit_ai']}/qtl vs always-Delhi Rs {bsum.loc['ALL','profit_always_delhi']}/qtl
Pick accuracy (AI picks same mandi as oracle): {bsum.loc['ALL','pick_accuracy_%']}%
Formula     : Profit = (Sell - Buy) - Distance*{TRANSPORT_RS_PER_QTL_KM} - Storage*days - Sell*SpoilRate*days
Total run time: {round(time.time() - t_start)} sec
"""
    open(f"{OUT}/progress_summary.txt", "w").write(txt)
    print("\n" + txt)
    print(f"Done. Check the '{OUT}' folder.")


if __name__ == "__main__":
    main()
