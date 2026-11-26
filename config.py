"""
config.py – Central configuration for AgriArbitrage AI.
Defines target crops, buy/sell mandis with coordinates, road distance lookup
(with optional OSRM routing), cost parameters, and project directories.
"""
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
WEATHER_CACHE_DIR = RAW_DIR / "weather"
RESULTS_DIR = BASE_DIR / "results"
DISTANCES_CACHE_FILE = RAW_DIR / "distances_osrm_cache.json"

for _d in (DATA_DIR, RAW_DIR, PROCESSED_DIR, WEATHER_CACHE_DIR, RESULTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ── Crops (Potato, Onion, Tomato, Wheat) ──────────────────────────────────────
CROPS = {
    "Potato": {
        "base": 1150, "min_price": 400, "max_price": 3200, "amp": 350, "vol": 45,
        "shrinkage_pct": 0.005, "store_per_day": 2.5, "msp": None,
        "peak_months": [4, 5, 6], "low_months": [1, 2, 3],
    },
    "Onion": {
        "base": 1600, "min_price": 400, "max_price": 6000, "amp": 650, "vol": 85,
        "shrinkage_pct": 0.010, "store_per_day": 3.5, "msp": None,
        "peak_months": [10, 11, 12], "low_months": [3, 4, 5],
    },
    "Tomato": {
        "base": 1850, "min_price": 300, "max_price": 8000, "amp": 950, "vol": 140,
        "shrinkage_pct": 0.025, "store_per_day": 7.0, "msp": None,
        "peak_months": [1, 2, 11, 12], "low_months": [6, 7, 8],
    },
    "Wheat": {
        "base": 2275, "min_price": 1900, "max_price": 3200, "amp": 180, "vol": 30,
        "shrinkage_pct": 0.002, "store_per_day": 1.5, "msp": 2275,
        "peak_months": [5, 6], "low_months": [10, 11],
    },
}

# ── Buy Markets (Punjab) & Sell Markets ───────────────────────────────────────
BUY_MANDIS = {
    "Amritsar":  {"state": "Punjab", "lat": 31.6340, "lon": 74.8723},
    "Jalandhar": {"state": "Punjab", "lat": 31.3260, "lon": 75.5762},
    "Ludhiana":  {"state": "Punjab", "lat": 30.9010, "lon": 75.8573},
    "Phagwara":  {"state": "Punjab", "lat": 31.2240, "lon": 75.7708},
}

SELL_MANDIS = {
    "Delhi":      {"state": "Delhi",     "lat": 28.7041, "lon": 77.1025},
    "Chandigarh": {"state": "Punjab",    "lat": 30.7333, "lon": 76.7794},
    "Jaipur":     {"state": "Rajasthan", "lat": 26.9124, "lon": 75.7873},
}

ALL_MANDIS = {**BUY_MANDIS, **SELL_MANDIS}
DEFAULT_BUY_MANDI = "Amritsar"

# ── Fallback Road Distances (km) ──────────────────────────────────────────────
DISTANCES_KM = {
    "Amritsar":  {"Amritsar": 0,   "Jalandhar": 82,  "Ludhiana": 141, "Phagwara": 103, "Delhi": 450, "Chandigarh": 230, "Jaipur": 640},
    "Jalandhar": {"Amritsar": 82,  "Jalandhar": 0,   "Ludhiana": 61,  "Phagwara": 22,  "Delhi": 375, "Chandigarh": 150, "Jaipur": 580},
    "Ludhiana":  {"Amritsar": 141, "Jalandhar": 61,  "Ludhiana": 0,   "Phagwara": 40,  "Delhi": 310, "Chandigarh": 100, "Jaipur": 530},
    "Phagwara":  {"Amritsar": 103, "Jalandhar": 22,  "Ludhiana": 40,  "Phagwara": 0,   "Delhi": 360, "Chandigarh": 135, "Jaipur": 565},
    "Delhi":     {"Amritsar": 450, "Jalandhar": 375, "Ludhiana": 310, "Phagwara": 360, "Delhi": 0,   "Chandigarh": 250, "Jaipur": 280},
    "Chandigarh":{"Amritsar": 230, "Jalandhar": 150, "Ludhiana": 100, "Phagwara": 135, "Delhi": 250, "Chandigarh": 0,   "Jaipur": 520},
    "Jaipur":    {"Amritsar": 640, "Jalandhar": 580, "Ludhiana": 530, "Phagwara": 565, "Delhi": 280, "Chandigarh": 520, "Jaipur": 0},
}

# ── Arbitrage Cost Parameters ─────────────────────────────────────────────────
FREIGHT_PER_QTL_KM = 0.22      # Rs per quintal per km
MANDI_FEE_PCT = 0.02           # 2% of sell price
LOADING_COST_PER_QTL = 15.0    # Loading & unloading cost (Rs/qtl)
HOLDING_COST_PER_QTL_DAY = 2.0 # Fallback storage/holding cost per day


def _load_distance_cache() -> dict:
    if DISTANCES_CACHE_FILE.exists():
        try:
            return json.loads(DISTANCES_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_distance_cache(cache: dict) -> None:
    try:
        DISTANCES_CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_distance_km(origin_mandi: str, dest_mandi: str, use_osrm: bool = True) -> int:
    """
    Return road distance (km) between two mandis.
    Tries cached OSRM driving route first, falls back to OSRM live query
    (if use_osrm=True), and then to the static DISTANCES_KM lookup table.
    """
    if origin_mandi == dest_mandi:
        return 0

    pair_key = f"{origin_mandi}->{dest_mandi}"
    cache = _load_distance_cache()
    if pair_key in cache:
        return int(round(cache[pair_key]))

    orig = ALL_MANDIS.get(origin_mandi)
    dest = ALL_MANDIS.get(dest_mandi)

    if use_osrm and orig and dest:
        try:
            import requests
            url = (
                f"https://router.project-osrm.org/route/v1/driving/"
                f"{orig['lon']},{orig['lat']};{dest['lon']},{dest['lat']}"
            )
            resp = requests.get(url, params={"overview": "false"}, timeout=4)
            if resp.status_code == 200:
                routes = resp.json().get("routes", [])
                if routes and routes[0].get("distance"):
                    km = int(round(routes[0]["distance"] / 1000.0))
                    cache[pair_key] = km
                    _save_distance_cache(cache)
                    return km
        except Exception:
            pass

    return int(DISTANCES_KM.get(origin_mandi, {}).get(dest_mandi, 450))
