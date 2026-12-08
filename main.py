"""
AgriArbitrage AI – Main Pipeline
=================================
Orchestrates all 6 modules in strict order:
  0. Data Loader               (data_loader.py)
  6. Weather Integration       (weather.py) -> feeds weather features to Module 1
  1. Crop Price Prediction     (price_prediction.py)
  2. Multi-Mandi Comparison    (mandi_comparison.py)
  5. Net Profit Calculation    (profit_calculator.py) -> formula shared by Modules 3 & 4
  3. Best Mandi Recommendation (mandi_recommendation.py)
  4. Best Time to Sell         (best_time_to_sell.py)
  -> results/progress_summary.txt

Usage:
  python main.py              # use cached data where available
  python main.py --refresh    # re-fetch Agmarknet & Open-Meteo data from APIs
"""
import argparse
import sys
import time
import warnings
from datetime import datetime

import pandas as pd
from dotenv import load_dotenv

from config import BASE_DIR, RESULTS_DIR

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

warnings.filterwarnings("ignore")


def main() -> None:
    load_dotenv(BASE_DIR / ".env", override=True)

    parser = argparse.ArgumentParser(description="AgriArbitrage AI – 6-Module Pipeline")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Fetch fresh data from data.gov.in Agmarknet API and Open-Meteo",
    )
    parser.add_argument(
        "--refresh-live",
        action="store_true",
        help="Fetch real Agmarknet observations only, without synthetic fallback or model training",
    )
    parser.add_argument(
        "--skip-weather",
        action="store_true",
        help="Skip live Open-Meteo weather API fetches (uses cached/default values)",
    )
    args = parser.parse_args()

    if args.refresh_live and (args.refresh or args.skip_weather):
        parser.error("--refresh-live cannot be combined with --refresh or --skip-weather")

    t_start = time.time()
    print("=" * 66)
    print("  AgriArbitrage AI – Real Data & 6-Module Pipeline")
    print("=" * 66)
    mode = "LIVE-ONLY" if args.refresh_live else ("REFRESH (API fetch enabled)" if args.refresh else "CACHED")
    print(f"  Mode: {mode}")

    if args.refresh_live:
        from data_loader import RAW_HISTORY_FILE, refresh_live_prices

        live_df = refresh_live_prices()
        latest_date = pd.to_datetime(live_df["date"]).max().date()
        latest_rows = live_df[pd.to_datetime(live_df["date"]).dt.date == latest_date]
        print(f"  Agmarknet observations saved: {len(live_df):,}")
        print(f"  Latest reported date: {latest_date}")
        print(f"  Crops: {live_df['crop'].nunique()} | Mandis: {live_df['mandi'].nunique()}")
        print(f"  Latest-date observations: {len(latest_rows):,}")
        print(f"  Raw live data: {RAW_HISTORY_FILE}")
        print("  No synthetic fallback or forecasts were generated.")
        return

    # ── STEP 0: Load Real / Fallback Data ─────────────────────────────────────
    print("\n[0] Loading mandi price data...")
    from data_loader import get_price_data

    df = get_price_data(refresh=args.refresh)
    src_counts = df["data_source"].value_counts().to_dict() if "data_source" in df.columns else {"synthetic": len(df)}
    data_source = "real" if src_counts.get("real", 0) > 0 and src_counts.get("real", 0) >= src_counts.get("synthetic", 0) else "synthetic"
    print(f"  Data source: {data_source} ({src_counts})")
    print(f"  Rows: {len(df):,} | Crops: {df['crop'].nunique()} | Mandis: {df['mandi'].nunique()}")
    print(f"  Date range: {pd.to_datetime(df['date']).min().date()} -> {pd.to_datetime(df['date']).max().date()}")

    # ── MODULE 6: Weather Integration (enriches price features for Module 1) ──
    if not args.skip_weather:
        from weather import run_weather_integration
        df = run_weather_integration(df, refresh=args.refresh)
    else:
        print("\n[6] Weather Integration... SKIPPED (--skip-weather)")
        for col, val in [("temp", 25.0), ("rain", 0.0), ("humidity_max", 60.0)]:
            if col not in df.columns:
                df[col] = val

    df.to_csv(RESULTS_DIR / "dataset_used.csv", index=False)

    # ── MODULE 1: Crop Price Prediction ───────────────────────────────────────
    from price_prediction import run_price_prediction
    predictions_df, test_store = run_price_prediction(df, return_backtest=True)

    # ── MODULE 2: Multi-Mandi Comparison ──────────────────────────────────────
    from mandi_comparison import run_mandi_comparison
    run_mandi_comparison(df, predictions_df)

    # ── MODULE 5: Net Profit Calculation ──────────────────────────────────────
    from profit_calculator import run_profit_calculation
    profit_df = run_profit_calculation(predictions_df, df)

    # ── MODULE 3: Best Mandi Recommendation ───────────────────────────────────
    from mandi_recommendation import run_mandi_recommendation
    run_mandi_recommendation(predictions_df, profit_df=profit_df, price_df=df, test_store=test_store)

    # ── MODULE 4: Best Time to Sell ───────────────────────────────────────────
    from best_time_to_sell import run_best_time_to_sell
    run_best_time_to_sell(predictions_df, price_df=df)

    # ── Write Progress Summary ────────────────────────────────────────────────
    best_model = "N/A"
    best_rmse = "N/A"
    best_mae = "N/A"
    best_mape = "N/A"
    best_r2 = "N/A"
    naive_rmse = "N/A"

    comp_path = RESULTS_DIR / "table_model_comparison.csv"
    if comp_path.exists():
        comp = pd.read_csv(comp_path)
        tuned = comp[comp["stage"] == "tuned"]
        if not tuned.empty:
            top_m = tuned.sort_values("RMSE").iloc[0]
            best_model = str(top_m["model"])
            best_rmse = f"{float(top_m['RMSE']):.3f}"
            best_mae = f"{float(top_m['MAE']):.3f}"
            best_mape = f"{float(top_m['MAPE']):.2f}"
            best_r2 = f"{float(top_m['R2']):.3f}"
        base = comp[comp["stage"] == "baseline"]
        if not base.empty:
            naive_rmse = f"{float(base.iloc[0]['RMSE']):.3f}"

    avg_profit = "N/A"
    delhi_profit = "N/A"
    pick_acc = "N/A"
    bt_path = RESULTS_DIR / "table_arbitrage_backtest.csv"
    if bt_path.exists():
        bt = pd.read_csv(bt_path)
        all_rows = bt[bt["crop"].astype(str).str.strip() == "ALL"]
        if not all_rows.empty:
            r = all_rows.iloc[0]
            avg_profit = f"{float(r['profit_ai']):.1f}"
            delhi_profit = f"{float(r['profit_always_delhi']):.1f}"
            pick_acc = f"{float(r['pick_accuracy_%']):.1f}"

    elapsed = round(time.time() - t_start, 1)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    summary_text = "\n".join([
        "PROGRESS SUMMARY – AgriArbitrage AI",
        "=" * 54,
        f"Data source : {data_source}",
        f"Last updated: {now_str}",
        f"Dataset     : {len(df):,} rows | {df['crop'].nunique()} crops | {df['mandi'].nunique()} mandis",
        f"Crops       : {', '.join(sorted(df['crop'].unique()))}",
        f"Mandis      : {', '.join(sorted(df['mandi'].unique()))}",
        "Modules     : Crop Price Prediction, Multi-Mandi Comparison, Best Mandi Recommendation, Best Time to Sell, Net Profit Calculation, Weather Integration",
        f"Best model  : {best_model} (tuned) RMSE={best_rmse}, MAE={best_mae}, MAPE={best_mape}%, R2={best_r2}",
        f"Naive base  : RMSE={naive_rmse}",
        f"Backtest    : AI strategy avg profit Rs {avg_profit}/qtl vs always-Delhi Rs {delhi_profit}/qtl",
        f"Pick accuracy (AI picks same mandi as oracle): {pick_acc}%",
        "Formula     : Profit = (Sell - Buy) - Distance*0.22 - MandiFee(2%) - Loading(15) - Shrinkage - Holding",
        f"Total runtime: {elapsed} sec",
    ]) + "\n"

    summary_path = RESULTS_DIR / "progress_summary.txt"
    summary_path.write_text(summary_text, encoding="utf-8")
    print("\n" + summary_text)
    print("✅ Pipeline complete! Run: python dashboard.py")


if __name__ == "__main__":
    main()
