"""
best_time_to_sell.py – Module 4: Best Time to Sell
===================================================
Evaluates expected net profit across forecast days 1 to 7 using Module 1's
1-, 3-, and 7-day forecasts (smoothly interpolated for days 2, 4, 5, 6) and
Module 5's calculate_net_profit function.

Outputs:
  - results/table_best_time_to_sell.csv (crop, best_sell_date, expected_price, expected_profit, advice, ...)
  - results/graph_best_time_to_sell.png
"""
import warnings
from datetime import date, timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from config import BUY_MANDIS, DEFAULT_BUY_MANDI, RESULTS_DIR, SELL_MANDIS, get_distance_km
from profit_calculator import calculate_net_profit, transit_days_for_distance

warnings.filterwarnings("ignore")


def _interpolate_daily_curve(current_p: float, f1: float, f3: float, f7: float) -> dict[int, float]:
    """Interpolate daily forecast prices for days 1..7 from anchor horizons (0, 1, 3, 7)."""
    xp = [0, 1, 3, 7]
    fp = [float(current_p), float(f1), float(f3), float(f7)]
    return {d: round(float(np.interp(d, xp, fp)), 2) for d in range(1, 8)}


def run_best_time_to_sell(predictions_df: pd.DataFrame, price_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    Module 4 entry point: Best Time to Sell.
    For each crop & buy mandi, finds which day (1..7) maximizes net profit.
    """
    print("\n[4] Best Time to Sell (Days 1–7)...")
    if predictions_df is None or predictions_df.empty:
        return pd.DataFrame()

    rows = []
    curve_rows = []
    crops = list(predictions_df["crop"].unique())
    buy_ms = [m for m in BUY_MANDIS if m in predictions_df["mandi"].unique()] or [DEFAULT_BUY_MANDI]
    sell_ms = list(SELL_MANDIS.keys())

    # Base date from latest observation date (or today)
    if "data_date" in predictions_df.columns and not predictions_df["data_date"].isna().all():
        base_dt = pd.to_datetime(predictions_df["data_date"].max()).date()
    elif price_df is not None and not price_df.empty:
        base_dt = pd.to_datetime(price_df["date"].max()).date()
    else:
        base_dt = date.today()

    for crop in crops:
        for buy_mandi in buy_ms:
            b_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == buy_mandi)]
            if b_sub.empty:
                continue
            b_row = b_sub.iloc[0]
            buy_price = float(b_row["current_price"])

            best_day = 1
            best_sell_mandi = sell_ms[0]
            best_profit = -np.inf
            best_price = buy_price

            day_best_profits = {}
            for sell_mandi in sell_ms:
                s_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == sell_mandi)]
                ref = s_sub.iloc[0] if not s_sub.empty else b_row
                curve = _interpolate_daily_curve(
                    ref["current_price"],
                    ref.get("forecast_1d", ref["current_price"]),
                    ref.get("forecast_3d", ref["current_price"]),
                    ref.get("forecast_7d", ref["current_price"]),
                )
                dist = get_distance_km(buy_mandi, sell_mandi)
                base_transit = transit_days_for_distance(dist)

                for d in range(1, 8):
                    wait_extra = max(0, d - 1)
                    res = calculate_net_profit(
                        crop,
                        buy_mandi,
                        sell_mandi,
                        buy_price,
                        curve[d],
                        distance_km=dist,
                        days_held=base_transit + wait_extra,
                    )
                    p = res["net_profit_per_qtl"]
                    if d not in day_best_profits or p > day_best_profits[d]:
                        day_best_profits[d] = p
                    if p > best_profit:
                        best_profit = p
                        best_day = d
                        best_sell_mandi = sell_mandi
                        best_price = curve[d]

            if buy_mandi == DEFAULT_BUY_MANDI:
                for d, p in sorted(day_best_profits.items()):
                    curve_rows.append({"crop": crop, "day": d, "profit": p})

            sell_date = (base_dt + timedelta(days=best_day)).isoformat()
            advice = "Sell now" if best_day == 1 else f"Wait {best_day} days"

            rows.append({
                "crop": crop,
                "buy_at": buy_mandi,
                "best_sell_mandi": best_sell_mandi,
                "best_sell_date": sell_date,
                "days_ahead": best_day,
                "buy_price": round(buy_price, 2),
                "expected_price": round(best_price, 2),
                "expected_profit": round(best_profit, 2),
                "advice": advice,
            })

    best_time_df = pd.DataFrame(rows)
    if not best_time_df.empty:
        best_time_df["_ord"] = np.where(best_time_df["buy_at"] == DEFAULT_BUY_MANDI, 0, 1)
        best_time_df = best_time_df.sort_values(["_ord", "crop", "buy_at"]).drop(columns=["_ord"]).reset_index(drop=True)
        out_csv = RESULTS_DIR / "table_best_time_to_sell.csv"
        best_time_df.to_csv(out_csv, index=False)
        print(f"  ✓ Saved {out_csv} ({len(best_time_df)} rows)")

        try:
            fig, axes = plt.subplots(1, 2, figsize=(13.5, 5))
            fig.suptitle("Module 4: Best Time to Sell (7-Day Expected Profit Outlook)", fontsize=13, fontweight="bold")

            # Left: 7-day curve for default buy mandi
            ax1 = axes[0]
            if curve_rows:
                cdf = pd.DataFrame(curve_rows)
                for crop in cdf["crop"].unique():
                    sub = cdf[cdf["crop"] == crop]
                    ax1.plot(sub["day"], sub["profit"], marker="o", linewidth=2, label=crop)
                ax1.axhline(0, color="#333333", linestyle="--", linewidth=0.9)
                ax1.set_xticks(range(1, 8))
                ax1.set_xlabel("Days Ahead (1 = Sell Now)")
                ax1.set_ylabel("Best Expected Net Profit (Rs/qtl)")
                ax1.set_title(f"Profit Curve Across Wait Days (Origin: {DEFAULT_BUY_MANDI})", fontsize=10.5)
                ax1.legend(fontsize=8.5)

            # Right: Best profit & recommended advice per crop from default origin
            ax2 = axes[1]
            sub_def = best_time_df[best_time_df["buy_at"] == DEFAULT_BUY_MANDI]
            if sub_def.empty:
                sub_def = best_time_df.drop_duplicates("crop")
            colors = ["#2e7d32" if v >= 0 else "#c62828" for v in sub_def["expected_profit"]]
            bars = ax2.barh(sub_def["crop"], sub_def["expected_profit"], color=colors, edgecolor="white")
            ax2.axvline(0, color="#333333", linestyle="--", linewidth=0.9)
            for bar, (_, row) in zip(bars, sub_def.iterrows()):
                v = row["expected_profit"]
                ax2.text(
                    v + (5 if v >= 0 else -5),
                    bar.get_y() + bar.get_height() / 2.0,
                    f"{row['advice']} ({row['best_sell_mandi']})",
                    va="center",
                    ha="left" if v >= 0 else "right",
                    fontsize=8.5,
                )
            ax2.set_xlabel("Expected Net Profit (Rs/qtl)")
            ax2.set_title("Optimal Timing & Destination Summary", fontsize=10.5)

            plt.tight_layout()
            plt.savefig(RESULTS_DIR / "graph_best_time_to_sell.png", dpi=130, bbox_inches="tight")
            plt.close()
            print("  Saved graph_best_time_to_sell.png")
        except Exception as e:
            print(f"  Graph warning: {e}")

    return best_time_df
