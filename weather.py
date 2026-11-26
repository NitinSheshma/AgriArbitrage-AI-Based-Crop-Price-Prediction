"""
weather.py – Module 6: Weather Integration
==========================================
Integrates real historical & forecast daily weather from Open-Meteo API
(free, no API key required) for every mandi location in config.py:
  - temperature (mean of daily max/min)
  - rainfall (precipitation_sum mm)
  - humidity (relative_humidity_2m_max %)

Caches API responses under data/raw/weather/ and merges weather features
into the price dataset for Module 1. Also plots weather feature importance.
"""
import json
import warnings
from datetime import date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from config import ALL_MANDIS, RESULTS_DIR, WEATHER_CACHE_DIR

warnings.filterwarnings("ignore")

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_VARS = "temperature_2m_max,temperature_2m_min,precipitation_sum,relative_humidity_2m_max"


def _parse_open_meteo_payload(payload: dict, mandi: str) -> pd.DataFrame:
    if not payload or "daily" not in payload:
        return pd.DataFrame()
    daily = payload["daily"]
    times = daily.get("time", [])
    if not times:
        return pd.DataFrame()

    tmax = pd.to_numeric(pd.Series(daily.get("temperature_2m_max", [])), errors="coerce")
    tmin = pd.to_numeric(pd.Series(daily.get("temperature_2m_min", [])), errors="coerce")
    rain = pd.to_numeric(pd.Series(daily.get("precipitation_sum", [])), errors="coerce")
    hum = pd.to_numeric(pd.Series(daily.get("relative_humidity_2m_max", [])), errors="coerce")

    df = pd.DataFrame({
        "date": pd.to_datetime(times),
        "mandi": mandi,
        "temp": ((tmax + tmin) / 2.0).round(2),
        "rain": rain.fillna(0.0).round(2),
        "humidity_max": hum.fillna(60.0).round(1),
    })
    return df


def _fetch_json_cached(cache_file: Path, url: str, params: dict, refresh: bool = False) -> dict:
    if cache_file.exists() and not refresh:
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        import requests
        resp = requests.get(url, params=params, timeout=20)
        if resp.status_code == 200:
            data = resp.json()
            cache_file.write_text(json.dumps(data), encoding="utf-8")
            return data
    except Exception as e:
        print(f"    Weather API warning ({cache_file.stem}): {e}")
    return {}


def get_weather_features(mandi: str, start_date, end_date, refresh: bool = False) -> pd.DataFrame:
    """
    Fetch (with local JSON cache) daily historical + forecast weather
    for one mandi between start_date and end_date + 7 days.
    """
    info = ALL_MANDIS.get(mandi)
    if not info:
        return pd.DataFrame()

    lat, lon = info["lat"], info["lon"]
    start_dt = pd.to_datetime(start_date).date()
    end_dt = pd.to_datetime(end_date).date()
    today = date.today()
    archive_cutoff = today - timedelta(days=2)

    parts = []

    # 1. Historical archive chunk (up to today - 2 days)
    if start_dt <= archive_cutoff:
        hist_end = min(end_dt, archive_cutoff)
        hist_cache = WEATHER_CACHE_DIR / f"{mandi}_archive_{start_dt}_{hist_end}.json"
        hist_data = _fetch_json_cached(
            hist_cache,
            ARCHIVE_URL,
            {
                "latitude": lat,
                "longitude": lon,
                "start_date": start_dt.isoformat(),
                "end_date": hist_end.isoformat(),
                "daily": WEATHER_VARS,
                "timezone": "Asia/Kolkata",
            },
            refresh=refresh,
        )
        hdf = _parse_open_meteo_payload(hist_data, mandi)
        if not hdf.empty:
            parts.append(hdf)

    # 2. Recent + 7-day forecast chunk (past 3 days through +7 days)
    fc_cache = WEATHER_CACHE_DIR / f"{mandi}_forecast_{today.isoformat()}.json"
    fc_data = _fetch_json_cached(
        fc_cache,
        FORECAST_URL,
        {
            "latitude": lat,
            "longitude": lon,
            "past_days": 3,
            "forecast_days": 8,
            "daily": WEATHER_VARS,
            "timezone": "Asia/Kolkata",
        },
        refresh=refresh,
    )
    fdf = _parse_open_meteo_payload(fc_data, mandi)
    if not fdf.empty:
        parts.append(fdf)

    if not parts:
        return pd.DataFrame()

    combined = (
        pd.concat(parts, ignore_index=True)
        .sort_values("date")
        .drop_duplicates(subset=["date", "mandi"], keep="last")
        .reset_index(drop=True)
    )
    return combined


def merge_weather(price_df: pd.DataFrame, refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Merge historical Open-Meteo daily weather into price_df by (date, mandi),
    and return (enriched_price_df, weather_all_df) including 7-day forecast rows.
    """
    if price_df.empty:
        return price_df, pd.DataFrame()

    start = price_df["date"].min()
    end = price_df["date"].max()
    mandis = sorted(price_df["mandi"].unique())

    weather_parts = []
    for mandi in mandis:
        wdf = get_weather_features(mandi, start, end, refresh=refresh)
        if not wdf.empty:
            weather_parts.append(wdf)
            print(f"    ✓ Weather loaded for {mandi} ({len(wdf)} days)")

    if not weather_parts:
        out = price_df.copy()
        for col, val in [("temp", 25.0), ("rain", 0.0), ("humidity_max", 60.0)]:
            if col not in out.columns:
                out[col] = val
        return out, pd.DataFrame()

    weather_all = pd.concat(weather_parts, ignore_index=True)
    weather_all["date"] = pd.to_datetime(weather_all["date"])

    out = price_df.copy()
    out["date"] = pd.to_datetime(out["date"])
    merged = out.merge(
        weather_all[["date", "mandi", "temp", "rain", "humidity_max"]],
        on=["date", "mandi"],
        how="left",
        suffixes=("_old", ""),
    )

    for col, fallback in [("temp", 25.0), ("rain", 0.0)]:
        old_col = f"{col}_old"
        if old_col in merged.columns:
            merged[col] = merged[col].fillna(merged[old_col])
            merged = merged.drop(columns=[old_col])
        merged[col] = merged[col].fillna(fallback)

    merged["humidity_max"] = merged["humidity_max"].fillna(60.0)
    return merged, weather_all


def plot_weather_feature_importance(feature_imp_df: pd.DataFrame) -> None:
    """
    Save results/graph_weather_importance.png highlighting weather features
    (temp, rain, humidity_max, rain7, temp7) alongside price & calendar features.
    Also saves results/graph_feature_importance.png if missing.
    """
    if feature_imp_df is None or feature_imp_df.empty:
        return

    imp = feature_imp_df.groupby("feature")["importance"].mean().sort_values(ascending=True)
    weather_keywords = ("temp", "rain", "humidity")
    colors = [
        "#1565c0" if any(k in feat.lower() for k in weather_keywords) else "#2e7d32"
        for feat in imp.index
    ]

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5), gridspec_kw={"width_ratios": [1.5, 1]})
    fig.suptitle("Module 6: Weather Integration & Feature Importance", fontsize=13, fontweight="bold")

    # Left panel: all features with weather highlighted in blue
    axes[0].barh(imp.index, imp.values, color=colors, edgecolor="white")
    axes[0].set_title("Model Feature Importance (Weather Features in Blue)", fontsize=11)
    axes[0].set_xlabel("Mean Importance Score")

    # Right panel: zoom into weather features only
    w_imp = imp[[f for f in imp.index if any(k in f.lower() for k in weather_keywords)]]
    if not w_imp.empty:
        axes[1].barh(w_imp.index, w_imp.values, color="#1565c0", edgecolor="white")
        axes[1].set_title("Weather Features Breakdown", fontsize=11)
        axes[1].set_xlabel("Importance Score")
    else:
        axes[1].set_visible(False)

    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "graph_weather_importance.png", dpi=130, bbox_inches="tight")
    plt.savefig(RESULTS_DIR / "graph_feature_importance.png", dpi=130, bbox_inches="tight")
    plt.close()
    print("  Saved graph_weather_importance.png & graph_feature_importance.png")


def run_weather_integration(price_df: pd.DataFrame, refresh: bool = False) -> pd.DataFrame:
    """
    Module 6 entry point: Weather Integration.
    Fetches historical + 7-day forecast weather via Open-Meteo, saves
    results/table_weather_summary.csv, and returns price_df with weather columns.
    """
    print("\n[6] Weather Integration (Open-Meteo)...")
    enriched, weather_all = merge_weather(price_df, refresh=refresh)

    today_dt = pd.Timestamp(date.today())
    summary_rows = []
    for mandi in sorted(ALL_MANDIS.keys()):
        if not weather_all.empty:
            sub = weather_all[weather_all["mandi"] == mandi].sort_values("date")
            hist = sub[sub["date"] <= today_dt]
            fc = sub[sub["date"] > today_dt]
            last_row = hist.iloc[-1] if not hist.empty else (sub.iloc[-1] if not sub.empty else None)
            if last_row is not None:
                summary_rows.append({
                    "mandi": mandi,
                    "state": ALL_MANDIS[mandi]["state"],
                    "last_date": pd.Timestamp(last_row["date"]).strftime("%Y-%m-%d"),
                    "temp_c": round(float(last_row["temp"]), 1),
                    "rain_mm": round(float(last_row["rain"]), 2),
                    "humidity_pct": round(float(last_row["humidity_max"]), 1),
                    "forecast_7d_temp_c": round(float(fc["temp"].mean()), 1) if not fc.empty else round(float(last_row["temp"]), 1),
                    "forecast_7d_rain_mm": round(float(fc["rain"].sum()), 1) if not fc.empty else 0.0,
                    "weather_source": "Open-Meteo",
                })
                continue

        # Fallback if weather API unreachable
        m_sub = enriched[enriched["mandi"] == mandi].sort_values("date")
        if not m_sub.empty:
            r = m_sub.iloc[-1]
            summary_rows.append({
                "mandi": mandi,
                "state": ALL_MANDIS[mandi]["state"],
                "last_date": pd.Timestamp(r["date"]).strftime("%Y-%m-%d"),
                "temp_c": round(float(r.get("temp", 25.0)), 1),
                "rain_mm": round(float(r.get("rain", 0.0)), 2),
                "humidity_pct": round(float(r.get("humidity_max", 60.0)), 1),
                "forecast_7d_temp_c": round(float(r.get("temp", 25.0)), 1),
                "forecast_7d_rain_mm": 0.0,
                "weather_source": "Fallback",
            })

    summary_df = pd.DataFrame(summary_rows)
    out_path = RESULTS_DIR / "table_weather_summary.csv"
    summary_df.to_csv(out_path, index=False)
    print(f"  ✓ Saved {out_path}")
    return enriched


if __name__ == "__main__":
    from data_loader import get_price_data
    df = get_price_data()
    enriched = run_weather_integration(df)
    print(enriched[["date", "mandi", "crop", "price", "temp", "rain", "humidity_max"]].tail(10))
