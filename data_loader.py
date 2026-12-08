"""
data_loader.py – Real Agmarknet Data Loader (with Synthetic Fallback)
=====================================================================
Fetches daily Indian mandi prices from data.gov.in Agmarknet API:
  state, district, market, commodity, arrival_date, min_price, max_price, modal_price

Reads DATA_GOV_API_KEY from .env (never hardcoded).
Saves raw responses to data/raw/ and cleaned daily series to data/processed/.
Appends newly fetched records each run so historical coverage grows.
Falls back to synthetic calibration ONLY when the API key is missing or the API fails.
"""
import json
import os
import time
import warnings
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from dotenv import load_dotenv

from config import ALL_MANDIS, BASE_DIR, CROPS, PROCESSED_DIR, RAW_DIR

warnings.filterwarnings("ignore")

AGMARKNET_URL = "https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070"
RAW_HISTORY_FILE = RAW_DIR / "agmarknet_raw.csv"
PROCESSED_FILE = PROCESSED_DIR / "prices_all.csv"

# data.gov.in gateway returns 502 for the default python-requests User-Agent,
# so we send a browser-like User-Agent with every request.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json",
}

MARKET_ALIASES = {
    "Amritsar":   ["Amritsar"],
    "Jalandhar":  ["Jalandhar", "Jallandhar"],
    "Ludhiana":   ["Ludhiana"],
    "Phagwara":   ["Phagwara"],
    "Delhi":      ["Delhi", "Azadpur", "Okhla", "Shahdara", "Keshopur", "Najafgarh"],
    "Chandigarh": ["Chandigarh"],
    "Jaipur":     ["Jaipur", "Muhana", "Chomu"],
}

FESTIVAL_SPIKES = {
    (1, 14): 0.08,   # Makar Sankranti
    (3, 25): 0.12,   # Holi
    (10, 2): 0.14,   # Navratri
    (10, 24): 0.18,  # Diwali
    (11, 1): 0.10,   # Post-Diwali
}


def _get_api_key() -> str:
    """Reload .env and return DATA_GOV_API_KEY without ever hardcoding keys."""
    load_dotenv(BASE_DIR / ".env", override=True)
    return os.getenv("DATA_GOV_API_KEY", "").strip()


def _fetch_agmarknet_state(crop: str, state: str, api_key: str, limit: int = 1000, max_pages: int = 5) -> list[dict]:
    """Fetch Agmarknet records for one (commodity, state) combination."""
    import requests

    records = []
    for page in range(max_pages):
        params = {
            "api-key": api_key,
            "format": "json",
            "filters[commodity]": crop,
            "filters[state]": state,
            "limit": limit,
            "offset": page * limit,
        }
        batch = None
        for attempt in range(3):
            try:
                resp = requests.get(
                    AGMARKNET_URL,
                    params=params,
                    headers=HEADERS,
                    timeout=(10, 90),
                )
                if resp.status_code == 200:
                    batch = resp.json().get("records", [])
                    break
                print(f"    API HTTP {resp.status_code} for {crop}/{state} (attempt {attempt + 1}/3)")
                if resp.status_code in (502, 503, 504):
                    time.sleep(2 * (attempt + 1))
                    continue
                break
            except Exception as e:
                print(f"    API request error for {crop}/{state} ({type(e).__name__})")
                time.sleep(2)

        if not batch:
            break
        records.extend(batch)
        if len(batch) < limit:
            break
        time.sleep(0.5)
    return records


def _parse_date(date_str: str):
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y"):
        try:
            return pd.Timestamp(datetime.strptime(date_str.strip(), fmt))
        except ValueError:
            continue
    return None


def _match_canonical_mandi(market_name: str, district_name: str, target_state: str):
    """Map Agmarknet market/district string to one of our configured mandis."""
    text = f"{market_name} {district_name}".lower()
    for mandi, info in ALL_MANDIS.items():
        if target_state and info["state"].lower() not in target_state.lower() and mandi != "Chandigarh":
            # Chandigarh APMC sometimes appears under Punjab or Chandigarh UT
            continue
        aliases = MARKET_ALIASES.get(mandi, [mandi])
        if any(alias.lower() in text for alias in aliases):
            return mandi
    return None


def _clean_price_series(df_series: pd.DataFrame) -> pd.DataFrame:
    """
    Clean one (crop, mandi) series:
      - modal_price only (> 0)
      - IQR outlier removal [Q1 - 2.5*IQR, Q3 + 2.5*IQR]
      - reindex to daily calendar dates
      - forward-fill gaps of at most 3 days
    """
    if df_series.empty:
        return df_series

    d = df_series.copy()
    d["date"] = pd.to_datetime(d["date"])
    d = d[d["price"] > 0].dropna(subset=["date", "price"])
    if d.empty:
        return d

    # Average multiple varieties/grades reported on the same date & mandi
    agg = {"price": "median", "min_price": "min", "max_price": "max", "arrivals": "sum"}
    d = (
        d.groupby("date", as_index=False)
        .agg({k: v for k, v in agg.items() if k in d.columns})
        .sort_values("date")
    )

    # Remove extreme statistical outliers if sufficient observations exist
    if len(d) >= 12:
        q1, q3 = d["price"].quantile([0.25, 0.75])
        iqr = max(q3 - q1, q1 * 0.15)
        d = d[(d["price"] >= max(1.0, q1 - 2.5 * iqr)) & (d["price"] <= q3 + 2.5 * iqr)]
    if d.empty:
        return d

    d = d.set_index("date")
    full_idx = pd.date_range(d.index.min(), d.index.max(), freq="D")
    d = d.reindex(full_idx)
    d["price"] = d["price"].ffill(limit=3)
    if "min_price" in d.columns:
        d["min_price"] = d["min_price"].ffill(limit=3)
    if "max_price" in d.columns:
        d["max_price"] = d["max_price"].ffill(limit=3)
    if "arrivals" in d.columns:
        d["arrivals"] = d["arrivals"].fillna(0.0)
    d = d.dropna(subset=["price"])
    d.index.name = "date"
    return d.reset_index()


def fetch_real_data(api_key: str) -> pd.DataFrame:
    """
    Query Agmarknet API across all configured crops & unique states,
    save raw files under data/raw/, and return cleaned records marked data_source='real'.
    """
    if not api_key:
        return pd.DataFrame()

    # Query once per (crop, state) to minimize API calls
    states = sorted({info["state"] for info in ALL_MANDIS.values()})
    raw_rows = []
    run_tag = date.today().isoformat()

    for crop in CROPS:
        for state in states:
            print(f"    Fetching Agmarknet: {crop} in {state}...")
            records = _fetch_agmarknet_state(crop, state, api_key)
            if not records:
                continue

            raw_json_path = RAW_DIR / f"agmarknet_{crop}_{state.replace(' ', '_')}_{run_tag}.json"
            try:
                raw_json_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
            except Exception:
                pass

            for r in records:
                dt = _parse_date(str(r.get("arrival_date", "")))
                try:
                    modal = float(str(r.get("modal_price", "0")).replace(",", ""))
                except ValueError:
                    modal = 0.0
                if dt is None or modal <= 0:
                    continue

                market_name = str(r.get("market", "")).strip()
                district_name = str(r.get("district", "")).strip()
                state_name = str(r.get("state", state)).strip()
                canonical_mandi = _match_canonical_mandi(market_name, district_name, state_name)
                if not canonical_mandi:
                    continue

                try:
                    p_min = float(str(r.get("min_price", modal)).replace(",", "")) or modal
                except ValueError:
                    p_min = modal
                try:
                    p_max = float(str(r.get("max_price", modal)).replace(",", "")) or modal
                except ValueError:
                    p_max = modal
                try:
                    arrivals = float(str(r.get("arrivals", r.get("arrival_quantity", "0"))).replace(",", ""))
                except ValueError:
                    arrivals = 0.0

                raw_rows.append({
                    "date": dt.strftime("%Y-%m-%d"),
                    "state": state_name,
                    "district": district_name,
                    "market": market_name,
                    "mandi": canonical_mandi,
                    "commodity": str(r.get("commodity", crop)).strip(),
                    "crop": crop,
                    "min_price": p_min,
                    "max_price": p_max,
                    "price": modal,
                    "arrivals": arrivals,
                    "data_source": "real",
                })

    if not raw_rows:
        return pd.DataFrame()

    raw_df = pd.DataFrame(raw_rows)

    # Append to data/raw/agmarknet_raw.csv so raw history grows each run
    if RAW_HISTORY_FILE.exists():
        try:
            prev_raw = pd.read_csv(RAW_HISTORY_FILE)
            raw_df = pd.concat([prev_raw, raw_df], ignore_index=True)
            raw_df = raw_df.drop_duplicates(subset=["date", "crop", "mandi", "market"], keep="last")
        except Exception:
            pass
    raw_df.to_csv(RAW_HISTORY_FILE, index=False)

    # Clean each (crop, mandi) daily series
    cleaned_parts = []
    for (crop, mandi), grp in raw_df.groupby(["crop", "mandi"]):
        c = _clean_price_series(grp)
        if not c.empty:
            c["crop"] = crop
            c["mandi"] = mandi
            c["state"] = ALL_MANDIS.get(mandi, {}).get("state", "")
            c["data_source"] = "real"
            cleaned_parts.append(c)

    if not cleaned_parts:
        return pd.DataFrame()
    return pd.concat(cleaned_parts, ignore_index=True)


def refresh_live_prices() -> pd.DataFrame:
    """Fetch Agmarknet observations without adding synthetic fallback rows."""
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("DATA_GOV_API_KEY is not configured in .env.")

    df = fetch_real_data(api_key)
    if df.empty:
        raise RuntimeError("Agmarknet returned no matching real market prices.")
    if not RAW_HISTORY_FILE.exists():
        raise RuntimeError("Agmarknet returned prices but the raw observation file was not saved.")
    return pd.read_csv(RAW_HISTORY_FILE, parse_dates=["date"])


def _festival_boost(dt: pd.Timestamp) -> float:
    for (m, d), boost in FESTIVAL_SPIKES.items():
        if dt.month == m and abs(dt.day - d) <= 3:
            return 1.0 + boost * max(0.0, 1.0 - abs(dt.day - d) / 3.0)
    return 1.0


def generate_synthetic_fallback(start: str = "2023-01-01", end: str | None = None) -> pd.DataFrame:
    """
    Generate statistically calibrated fallback mandi data for all crops and mandis
    in config.py up to today's date, marked data_source='synthetic'.
    Used ONLY when data.gov.in API key is absent or API fetch fails.
    """
    end_str = end or date.today().isoformat()
    dates = pd.date_range(start, end_str, freq="D")
    n = len(dates)
    t = np.arange(n)
    rng = np.random.default_rng(42)

    # Synthetic seasonal weather baseline (replaced by Open-Meteo in Module 6)
    rain = np.array([
        rng.gamma(3.0, 7.5) if d.month in (6, 7, 8, 9)
        else (rng.gamma(1.4, 2.5) if d.month in (10, 11) else rng.gamma(0.4, 1.2))
        for d in dates
    ])
    temp = np.clip(22 + 14 * np.sin(2 * np.pi * (t - 50) / 365) + rng.normal(0, 1.8, n), 4, 46)

    demand_premium = {
        "Amritsar": -0.05,
        "Jalandhar": -0.03,
        "Ludhiana": -0.01,
        "Phagwara": -0.02,
        "Delhi": 0.11,
        "Chandigarh": 0.05,
        "Jaipur": 0.08,
    }

    rows = []
    for crop, cp in CROPS.items():
        trend = cp["base"] * 0.035 / 365.0
        shock = np.cumsum(rng.normal(0, cp["vol"] * 0.25, n))
        shock -= pd.Series(shock).rolling(90, min_periods=1).mean().values
        season = cp["amp"] * np.sin(2 * np.pi * (t - 110) / 365.0)
        peak_boost = np.array([
            0.14 * cp["base"] if dates[i].month in cp["peak_months"]
            else (-0.09 * cp["base"] if dates[i].month in cp["low_months"] else 0.0)
            for i in range(n)
        ])
        rain_effect = pd.Series(rain).rolling(14, min_periods=1).mean().values * 3.0
        floor_price = cp["msp"] if cp["msp"] else cp["min_price"]
        base_price = cp["base"] + trend * t + season + shock + peak_boost + rain_effect

        for mandi, minfo in ALL_MANDIS.items():
            prem = demand_premium.get(mandi, 0.0)
            local = np.cumsum(rng.normal(0, 0.8, n))
            local -= pd.Series(local).rolling(30, min_periods=1).mean().values
            local = 0.04 * cp["base"] * local / (np.std(local) + 1e-9)

            arrivals_base = 120.0 if mandi in ("Delhi", "Jaipur") else 75.0
            for i in range(n):
                fest = _festival_boost(dates[i])
                raw_p = (base_price[i] * (1.0 + prem) + local[i]) * fest
                modal = max(floor_price, min(cp["max_price"], raw_p + rng.normal(0, cp["vol"] * 0.45)))
                spread = max(30.0, modal * 0.06)
                arr = max(5.0, arrivals_base * (1.15 - 0.15 * np.sin(2 * np.pi * (t[i] - 110) / 365.0)) + rng.normal(0, 12))
                rows.append({
                    "date": dates[i],
                    "crop": crop,
                    "mandi": mandi,
                    "state": minfo["state"],
                    "price": round(float(modal), 1),
                    "min_price": round(float(max(floor_price, modal - spread)), 1),
                    "max_price": round(float(min(cp["max_price"], modal + spread)), 1),
                    "arrivals": round(float(arr), 1),
                    "rain": round(float(rain[i]), 2),
                    "temp": round(float(temp[i]), 1),
                    "data_source": "synthetic",
                })

    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    return df


def _merge_and_grow_history(new_df: pd.DataFrame) -> pd.DataFrame:
    """
    Append new rows into existing data/processed/prices_all.csv so history grows,
    preferring real observations over synthetic for any identical (date, crop, mandi).
    """
    new_df = new_df.copy()
    new_df["date"] = pd.to_datetime(new_df["date"])

    if PROCESSED_FILE.exists():
        try:
            prev = pd.read_csv(PROCESSED_FILE, parse_dates=["date"])
            # Keep only target crops & mandis so stale demo categories don't pollute
            prev = prev[prev["crop"].isin(CROPS) & prev["mandi"].isin(ALL_MANDIS)]
            combined = pd.concat([prev, new_df], ignore_index=True)
        except Exception:
            combined = new_df
    else:
        combined = new_df

    # Rank 'real' above 'synthetic' on exact duplicate keys
    combined["_src_rank"] = np.where(combined.get("data_source", "synthetic") == "real", 1, 0)
    combined = (
        combined.sort_values(["date", "crop", "mandi", "_src_rank"])
        .drop_duplicates(subset=["date", "crop", "mandi"], keep="last")
        .drop(columns=["_src_rank"])
        .sort_values(["crop", "mandi", "date"])
        .reset_index(drop=True)
    )
    return combined


def get_price_data(refresh: bool = False) -> pd.DataFrame:
    """
    Load cleaned daily mandi prices.
    When refresh=True or processed cache is missing, attempts data.gov.in API first,
    then falls back to synthetic calibration if API key is missing or fails.
    """
    if PROCESSED_FILE.exists() and not refresh:
        df = pd.read_csv(PROCESSED_FILE, parse_dates=["date"])
        valid_crops = set(df["crop"].unique()) == set(CROPS.keys())
        valid_mandis = set(df["mandi"].unique()) == set(ALL_MANDIS.keys())
        if valid_crops and valid_mandis and not df.empty:
            print(f"  Loaded cached processed data from {PROCESSED_FILE}")
            print(f"  Rows: {len(df):,}  Crops: {df['crop'].nunique()}  Mandis: {df['mandi'].nunique()}")
            return df
        print("  Processed cache schema incomplete – rebuilding...")

    api_key = _get_api_key()
    real_df = pd.DataFrame()

    if api_key:
        print("  Fetching real mandi data from data.gov.in Agmarknet API...")
        try:
            real_df = fetch_real_data(api_key)
            if not real_df.empty:
                print(f"  ✓ Fetched {len(real_df):,} cleaned real rows from Agmarknet")
            else:
                print("  ! Agmarknet returned 0 matching rows – using synthetic fallback")
        except Exception as e:
            print(f"  ! Agmarknet fetch failed ({type(e).__name__}) – using synthetic fallback")
    else:
        print("  DATA_GOV_API_KEY not found in .env – falling back to synthetic data")

    if real_df.empty:
        df = generate_synthetic_fallback()
    else:
        # Fill only missing (crop, mandi) pairs with synthetic fallback if API had gaps
        syn_df = generate_synthetic_fallback()
        real_combos = set(zip(real_df["crop"], real_df["mandi"]))
        missing_mask = [
            (c, m) not in real_combos for c, m in zip(syn_df["crop"], syn_df["mandi"])
        ]
        syn_missing = syn_df[missing_mask]
        df = pd.concat([real_df, syn_missing], ignore_index=True)

    df = _merge_and_grow_history(df)
    for col, default_val in [("rain", 0.0), ("temp", 25.0), ("arrivals", 0.0)]:
        if col not in df.columns:
            df[col] = default_val
        df[col] = df[col].fillna(default_val)

    df.to_csv(PROCESSED_FILE, index=False)
    src_counts = df["data_source"].value_counts().to_dict()
    print(f"  Saved {len(df):,} rows to {PROCESSED_FILE} (sources: {src_counts})")
    return df


if __name__ == "__main__":
    data = get_price_data(refresh=True)
    print("\nData summary:", data["data_source"].value_counts().to_dict())
    print(data.tail())