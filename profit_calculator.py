"""
profit_calculator.py – Module 5: Net Profit Calculation
======================================================
Single source of truth for crop arbitrage net profit calculations:
  net_profit = forecast_sell_price - buy_price
               - (distance_km * freight_per_km_per_qtl)
               - mandi_fee
               - loading_unloading_cost
               - shrinkage_loss (percent of price, by crop)
               - holding_cost (when holding for wait_days > 0)

Reused by Module 3 (Best Mandi Recommendation), Module 4 (Best Time to Sell),
and chat_engine.py.
Saves: results/table_profit_breakdown.csv & results/graph_arbitrage_profit.png
"""
import warnings

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from config import (
    BUY_MANDIS,
    CROPS,
    FREIGHT_PER_QTL_KM,
    HOLDING_COST_PER_QTL_DAY,
    LOADING_COST_PER_QTL,
    MANDI_FEE_PCT,
    RESULTS_DIR,
    SELL_MANDIS,
    get_distance_km,
)

warnings.filterwarnings("ignore")

EXTRA_CROPS = {
    "Rice":   {"shrinkage_pct": 0.002, "store_per_day": 2.0},
    "Garlic": {"shrinkage_pct": 0.008, "store_per_day": 5.0},
}


def transit_days_for_distance(distance_km: float) -> int:
    """Estimate transit/handling days from road distance."""
    return max(1, int((float(distance_km) + 399) // 400))


def calculate_net_profit(
    crop: str,
    buy_mandi: str,
    sell_mandi: str,
    buy_price: float,
    sell_price: float,
    distance_km: float | None = None,
    days_held: int = 0,
) -> dict:
    """
    Calculate itemized arbitrage costs and net profit per quintal.
    """
    crop_title = (crop or "").strip().title()
    crop_cfg = CROPS.get(crop_title) or EXTRA_CROPS.get(crop_title) or {"shrinkage_pct": 0.005, "store_per_day": HOLDING_COST_PER_QTL_DAY}

    if distance_km is None:
        dist = float(get_distance_km(buy_mandi, sell_mandi))
    else:
        dist = float(distance_km)

    buy_p = float(buy_price)
    sell_p = float(sell_price)
    hold_d = max(0, int(days_held or 0))

    gross_margin = sell_p - buy_p
    freight_cost = dist * FREIGHT_PER_QTL_KM
    mandi_fee = sell_p * MANDI_FEE_PCT
    loading_unloading_cost = LOADING_COST_PER_QTL
    shrinkage_loss = sell_p * float(crop_cfg.get("shrinkage_pct", 0.005))
    holding_cost = hold_d * float(crop_cfg.get("store_per_day", HOLDING_COST_PER_QTL_DAY))

    total_cost = freight_cost + mandi_fee + loading_unloading_cost + shrinkage_loss + holding_cost
    net_profit = gross_margin - total_cost

    return {
        "crop": crop_title,
        "buy_at": buy_mandi,
        "sell_at": sell_mandi,
        "buy_price": round(buy_p, 2),
        "forecast_sell_price": round(sell_p, 2),
        "distance_km": int(round(dist)),
        "days_held": hold_d,
        "gross_margin": round(gross_margin, 2),
        "freight_cost": round(freight_cost, 2),
        "mandi_fee": round(mandi_fee, 2),
        "loading_unloading_cost": round(loading_unloading_cost, 2),
        "shrinkage_loss": round(shrinkage_loss, 2),
        "holding_cost": round(holding_cost, 2),
        "total_cost": round(total_cost, 2),
        "net_profit_per_qtl": round(net_profit, 2),
    }


def run_profit_calculation(predictions_df: pd.DataFrame, price_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    Module 5 entry point: Net Profit Calculation.
    Computes itemized net profit for every (crop, buy_mandi -> sell_mandi) route
    using 3-day ML forecast prices.
    """
    print("\n[5] Net Profit Calculation...")
    if predictions_df is None or predictions_df.empty:
        return pd.DataFrame()

    rows = []
    crops = predictions_df["crop"].unique()
    buy_ms = [m for m in BUY_MANDIS if m in predictions_df["mandi"].unique()] or ["Amritsar"]
    sell_ms = [m for m in SELL_MANDIS if m in predictions_df["mandi"].unique()] or list(SELL_MANDIS.keys())

    for crop in crops:
        for buy_mandi in buy_ms:
            b_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == buy_mandi)]
            if b_sub.empty:
                continue
            buy_price = float(b_sub.iloc[0]["current_price"])

            for sell_mandi in sell_ms:
                s_sub = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == sell_mandi)]
                sell_price = float(s_sub.iloc[0]["forecast_3d"]) if not s_sub.empty else float(b_sub.iloc[0]["forecast_3d"])
                dist = get_distance_km(buy_mandi, sell_mandi)
                days = transit_days_for_distance(dist)
                rows.append(calculate_net_profit(crop, buy_mandi, sell_mandi, buy_price, sell_price, distance_km=dist, days_held=days))

    profit_df = pd.DataFrame(rows)
    if not profit_df.empty:
        profit_df = profit_df.sort_values(["crop", "net_profit_per_qtl"], ascending=[True, False]).reset_index(drop=True)
        out_csv = RESULTS_DIR / "table_profit_breakdown.csv"
        profit_df.to_csv(out_csv, index=False)
        print(f"  ✓ Saved {out_csv} ({len(profit_df)} routes)")

        # Graph: Top crop -> sell mandi net profit & cost structure (from Amritsar / best buy)
        try:
            best_routes = (
                profit_df.sort_values("net_profit_per_qtl", ascending=False)
                .drop_duplicates(["crop", "sell_at"])
                .sort_values("net_profit_per_qtl", ascending=True)
            )
            fig, ax = plt.subplots(figsize=(11, 6))
            labels = [f"{r['crop']} ({r['buy_at']} → {r['sell_at']})" for _, r in best_routes.iterrows()]
            vals = best_routes["net_profit_per_qtl"].values
            colors = ["#2e7d32" if v >= 0 else "#c62828" for v in vals]
            bars = ax.barh(labels, vals, color=colors, edgecolor="white")
            ax.axvline(0, color="#333333", linestyle="--", linewidth=1)
            for bar, v in zip(bars, vals):
                offset = 4 if v >= 0 else -4
                ha = "left" if v >= 0 else "right"
                ax.text(v + offset, bar.get_y() + bar.get_height() / 2.0, f"Rs {v:.1f}", va="center", ha=ha, fontsize=9)
            ax.set_xlabel("Expected Net Profit per Quintal (Rs)", fontsize=11)
            ax.set_title("Module 5: Net Profit Calculation by Crop & Best Route", fontsize=13, fontweight="bold")
            plt.tight_layout()
            plt.savefig(RESULTS_DIR / "graph_arbitrage_profit.png", dpi=130, bbox_inches="tight")
            plt.close()
            print("  Saved graph_arbitrage_profit.png")
        except Exception as e:
            print(f"  Graph warning: {e}")

    return profit_df
