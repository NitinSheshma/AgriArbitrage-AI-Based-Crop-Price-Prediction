"""
mandi_comparison.py – Module 2: Multi-Mandi Comparison
======================================================
Compares current and ML-forecast prices across all configured buy & sell
mandis for each crop, using real OSRM driving distances (with lookup fallback).

Outputs:
  - results/table_multi_mandi_comparison.csv
  - results/graph_multi_mandi_comparison.png
"""
import warnings

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from config import ALL_MANDIS, BUY_MANDIS, DEFAULT_BUY_MANDI, RESULTS_DIR, get_distance_km

warnings.filterwarnings("ignore")


def run_mandi_comparison(price_df: pd.DataFrame, predictions_df: pd.DataFrame) -> pd.DataFrame:
    """
    Module 2 entry point: Multi-Mandi Comparison.
    Produces columns: crop, mandi, current_price, forecast_price, price_gap, distance_km
    (plus state and mandi_type for dashboard filtering).
    """
    print("\n[2] Multi-Mandi Comparison...")
    if price_df is None or price_df.empty:
        return pd.DataFrame()

    rows = []
    crops = list(predictions_df["crop"].unique()) if (predictions_df is not None and not predictions_df.empty) else sorted(price_df["crop"].unique())

    for crop in crops:
        crop_prices = price_df[price_df["crop"] == crop]
        for mandi, info in ALL_MANDIS.items():
            m_data = crop_prices[crop_prices["mandi"] == mandi].sort_values("date")
            current_price = float(m_data.iloc[-1]["price"]) if not m_data.empty else np.nan

            pred_row = pd.DataFrame()
            if predictions_df is not None and not predictions_df.empty:
                pred_row = predictions_df[(predictions_df["crop"] == crop) & (predictions_df["mandi"] == mandi)]

            if not pred_row.empty:
                forecast_price = float(pred_row.iloc[0]["forecast_3d"])
            elif pd.notna(current_price):
                forecast_price = current_price
            else:
                forecast_price = np.nan

            if pd.isna(current_price) or pd.isna(forecast_price):
                continue

            dist = get_distance_km(DEFAULT_BUY_MANDI, mandi)
            price_gap = round(forecast_price - current_price, 2)

            rows.append({
                "crop": crop,
                "mandi": mandi,
                "current_price": round(current_price, 2),
                "forecast_price": round(forecast_price, 2),
                "price_gap": price_gap,
                "distance_km": dist,
                "state": info.get("state", ""),
                "mandi_type": "buy" if mandi in BUY_MANDIS else "sell",
            })

    comparison_df = pd.DataFrame(rows)
    if not comparison_df.empty:
        out_csv = RESULTS_DIR / "table_multi_mandi_comparison.csv"
        comparison_df.to_csv(out_csv, index=False)
        print(f"  ✓ Saved {out_csv} ({len(comparison_df)} rows)")

        try:
            crops_plot = list(comparison_df["crop"].unique())[:4]
            n = len(crops_plot)
            ncols = min(2, n)
            nrows = (n + ncols - 1) // ncols
            fig, axes = plt.subplots(nrows, ncols, figsize=(6.5 * ncols, 4.2 * nrows))
            axes_flat = np.atleast_1d(axes).ravel()
            fig.suptitle("Module 2: Multi-Mandi Comparison (Current vs 3-Day Forecast)", fontsize=13, fontweight="bold")

            for ax, crop in zip(axes_flat, crops_plot):
                sub = comparison_df[comparison_df["crop"] == crop]
                x = np.arange(len(sub))
                w = 0.36
                ax.bar(x - w / 2, sub["current_price"], w, label="Current Price", color="#1565c0", alpha=0.88)
                ax.bar(x + w / 2, sub["forecast_price"], w, label="Forecast (3d)", color="#2e7d32", alpha=0.88)
                ax.set_xticks(x)
                ax.set_xticklabels(sub["mandi"], rotation=30, ha="right", fontsize=8.5)
                ax.set_ylabel("Rs/quintal")
                ax.set_title(crop, fontsize=11, fontweight="bold")
                ax.legend(fontsize=8)

            for ax in axes_flat[len(crops_plot):]:
                ax.set_visible(False)

            plt.tight_layout()
            plt.savefig(RESULTS_DIR / "graph_multi_mandi_comparison.png", dpi=130, bbox_inches="tight")
            plt.close()
            print("  Saved graph_multi_mandi_comparison.png")
        except Exception as e:
            print(f"  Graph warning: {e}")

    return comparison_df
