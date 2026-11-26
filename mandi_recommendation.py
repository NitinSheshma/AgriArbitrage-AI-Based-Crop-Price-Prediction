"""
mandi_recommendation.py – Module 3: Best Mandi Recommendation
=============================================================
Ranks all sell mandis by net profit per quintal (reusing Module 5's
calculate_net_profit) and marks the optimal recommendation per crop & buy market.

Runs a chronological walk-forward arbitrage backtest on Module 1's test-set
predictions vs Always-Delhi, Random, and Oracle baselines.

Outputs:
  - results/arbitrage_recommendation_latest.csv
  - results/table_arbitrage_backtest.csv  (crop column + ALL summary row)
  - results/arbitrage_backtest_daily.csv
"""
import warnings

import numpy as np
import pandas as pd

from config import BUY_MANDIS, DEFAULT_BUY_MANDI, RESULTS_DIR, SELL_MANDIS, get_distance_km
from profit_calculator import calculate_net_profit, transit_days_for_distance

warnings.filterwarnings("ignore")


def run_mandi_recommendation(
    predictions_df: pd.DataFrame,
    profit_df: pd.DataFrame | None = None,
    price_df: pd.DataFrame | None = None,
    test_store: dict | None = None,
) -> pd.DataFrame:
    """
    Module 3 entry point: Best Mandi Recommendation.
    """
    print("\n[3] Best Mandi Recommendation...")
    if predictions_df is None or predictions_df.empty:
        return pd.DataFrame()

    rows = []
    crops = list(predictions_df["crop"].unique())
    buy_ms = [m for m in BUY_MANDIS if m in predictions_df["mandi"].unique()] or [DEFAULT_BUY_MANDI]
    sell_ms = list(SELL_MANDIS.keys())

    for crop in crops:
        for buy_mandi in buy_ms:
            b_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == buy_mandi)]
            if b_sub.empty:
                continue
            buy_price = float(b_sub.iloc[0]["current_price"])

            options = []
            for sell_mandi in sell_ms:
                s_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == sell_mandi)]
                forecast_price = float(s_sub.iloc[0]["forecast_3d"]) if not s_sub.empty else float(b_sub.iloc[0]["forecast_3d"])
                dist = get_distance_km(buy_mandi, sell_mandi)
                days = transit_days_for_distance(dist)

                res = calculate_net_profit(crop, buy_mandi, sell_mandi, buy_price, forecast_price, distance_km=dist, days_held=days)
                options.append({
                    "crop": crop,
                    "buy_at": buy_mandi,
                    "sell_at": sell_mandi,
                    "buy_price": round(buy_price, 2),
                    "forecast_price": round(forecast_price, 2),
                    "distance_km": dist,
                    "days_held": days,
                    "net_profit_per_qtl": round(res["net_profit_per_qtl"], 1),
                    "recommended": False,
                    "reason": "",
                })

            if options:
                options.sort(key=lambda r: r["net_profit_per_qtl"], reverse=True)
                best = options[0]
                best["recommended"] = True
                for rank_idx, opt in enumerate(options):
                    if rank_idx == 0:
                        if opt["net_profit_per_qtl"] > 0:
                            opt["reason"] = (
                                f"Best net profit (+Rs {opt['net_profit_per_qtl']:.1f}/qtl) "
                                f"across {opt['distance_km']} km to {opt['sell_at']}"
                            )
                        else:
                            opt["reason"] = (
                                f"Lowest expected loss (Rs {opt['net_profit_per_qtl']:.1f}/qtl); "
                                f"consider local sale or waiting"
                            )
                    else:
                        diff = best["net_profit_per_qtl"] - opt["net_profit_per_qtl"]
                        opt["reason"] = f"Rs {diff:.1f}/qtl lower than {best['sell_at']}"
                rows.extend(options)

    rec_df = pd.DataFrame(rows)
    if not rec_df.empty:
        # Order Amritsar first so default lookups find origin quickly while preserving all buy mandis
        rec_df["_order"] = np.where(rec_df["buy_at"] == DEFAULT_BUY_MANDI, 0, 1)
        rec_df = rec_df.sort_values(["_order", "crop", "buy_at", "net_profit_per_qtl"], ascending=[True, True, True, False]).drop(columns=["_order"]).reset_index(drop=True)
        out_rec = RESULTS_DIR / "arbitrage_recommendation_latest.csv"
        rec_df.to_csv(out_rec, index=False)
        print(f"  ✓ Saved {out_rec} ({len(rec_df)} routes)")

    # ── Walk-forward backtest on Module 1 chronological test predictions ───────
    _run_backtest(crops, price_df, test_store)
    return rec_df


def _run_backtest(crops: list[str], price_df: pd.DataFrame | None, test_store: dict | None) -> None:
    if price_df is None or price_df.empty:
        return

    log_rows = []
    sell_ms = list(SELL_MANDIS.keys())

    if test_store:
        for crop in crops:
            src_series = (
                price_df[(price_df["crop"] == crop) & (price_df["mandi"] == DEFAULT_BUY_MANDI)]
                .assign(date=lambda x: pd.to_datetime(x["date"]))
                .set_index("date")["price"]
            )
            first_bundle = next((test_store[(crop, m)] for m in sell_ms if (crop, m) in test_store), None)
            if first_bundle is None or src_series.empty:
                continue

            # Build quick date-indexed lookup per sell mandi
            mandi_maps = {}
            for sm in sell_ms:
                b = test_store.get((crop, sm))
                if b:
                    dts = pd.to_datetime(b["dates"])
                    mandi_maps[sm] = {
                        pd.Timestamp(dt): (float(pred_p), float(real_p))
                        for dt, pred_p, real_p in zip(dts, b["pred"], b["actual"])
                    }

            for dt in pd.to_datetime(first_bundle["dates"]):
                dt_ts = pd.Timestamp(dt)
                if dt_ts not in src_series.index:
                    continue
                buy_p = float(src_series.loc[dt_ts])
                options = {}
                for sm in sell_ms:
                    pair = mandi_maps.get(sm, {}).get(dt_ts)
                    if pair is None:
                        continue
                    f_price, real_price = pair
                    dist = get_distance_km(DEFAULT_BUY_MANDI, sm)
                    days = transit_days_for_distance(dist)
                    options[sm] = {
                        "pred_profit": calculate_net_profit(crop, DEFAULT_BUY_MANDI, sm, buy_p, f_price, dist, days)["net_profit_per_qtl"],
                        "real_profit": calculate_net_profit(crop, DEFAULT_BUY_MANDI, sm, buy_p, real_price, dist, days)["net_profit_per_qtl"],
                    }
                if not options:
                    continue
                ai_pick = max(options, key=lambda m: options[m]["pred_profit"])
                oracle_pick = max(options, key=lambda m: options[m]["real_profit"])
                delhi_profit = options.get("Delhi", next(iter(options.values())))["real_profit"]
                log_rows.append({
                    "date": dt_ts.strftime("%Y-%m-%d"),
                    "crop": crop,
                    "ai_pick": ai_pick,
                    "oracle_pick": oracle_pick,
                    "profit_ai": options[ai_pick]["real_profit"],
                    "profit_always_delhi": delhi_profit,
                    "profit_random": float(np.mean([v["real_profit"] for v in options.values()])),
                    "profit_oracle": options[oracle_pick]["real_profit"],
                })

    if not log_rows:
        return

    bt = pd.DataFrame(log_rows)
    bt.to_csv(RESULTS_DIR / "arbitrage_backtest_daily.csv", index=False)

    summary_rows = []
    for crop in crops:
        sub = bt[bt["crop"] == crop]
        if sub.empty:
            continue
        summary_rows.append({
            "crop": crop,
            "profit_ai": round(float(sub["profit_ai"].mean()), 1),
            "profit_always_delhi": round(float(sub["profit_always_delhi"].mean()), 1),
            "profit_random": round(float(sub["profit_random"].mean()), 1),
            "profit_oracle": round(float(sub["profit_oracle"].mean()), 1),
            "pick_accuracy_%": round(float((sub["ai_pick"] == sub["oracle_pick"]).mean() * 100.0), 1),
        })

    if summary_rows:
        summary_rows.append({
            "crop": "ALL",
            "profit_ai": round(float(bt["profit_ai"].mean()), 1),
            "profit_always_delhi": round(float(bt["profit_always_delhi"].mean()), 1),
            "profit_random": round(float(bt["profit_random"].mean()), 1),
            "profit_oracle": round(float(bt["profit_oracle"].mean()), 1),
            "pick_accuracy_%": round(float((bt["ai_pick"] == bt["oracle_pick"]).mean() * 100.0), 1),
        })
        bt_sum = pd.DataFrame(summary_rows)
        bt_sum.to_csv(RESULTS_DIR / "table_arbitrage_backtest.csv", index=False)
        all_r = summary_rows[-1]
        print(f"  ✓ Saved table_arbitrage_backtest.csv | AI avg=Rs {all_r['profit_ai']}/qtl | Pick acc={all_r['pick_accuracy_%']}%")
