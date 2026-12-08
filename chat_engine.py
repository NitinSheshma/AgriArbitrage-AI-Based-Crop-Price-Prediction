# ── Chat engine for AgriArbitrage AI Assistant (Groq LLM) ───────────────────
"""
chat_engine.py
==============
Wraps existing project logic (CSV data, profit formula) into 4 LLM tools,
runs the Groq tool-use loop, and returns a reply + list of tools used.

Imported and called by dashboard.py at the POST /api/chat endpoint.
"""

import json
import logging
import os
import csv
import time
from collections import defaultdict
from pathlib import Path
from statistics import median

# ── Load .env from project directory ─────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

try:
    from dotenv import load_dotenv
    load_dotenv(ENV_PATH, override=True)
except ImportError:
    pass   # dotenv not installed; rely on the env variable being set externally

# ── Config (change model here only) ─────────────────────────────────────────
GROQ_MODEL        = "openai/gpt-oss-120b"   # current Groq model supporting function calling
CHAT_LANGUAGES    = {
    "en": "English",
    "pa": "Punjabi",
    "hi": "Hindi",
    "mr": "Marathi",
    "bn": "Bengali",
    "ta": "Tamil",
}
MAX_TOOL_ROUNDS   = 5
MAX_MSG_CHARS     = 500
MAX_HISTORY_MSGS  = 10

RESULTS_DIR = BASE_DIR / "results"

# ── Rate limiter (10 req / 60 s per IP) ───────────────────────────────────────
_rate: dict = defaultdict(list)
RATE_LIMIT  = 10
RATE_WINDOW = 60   # seconds


def check_rate_limit(ip: str) -> bool:
    """Return True if the request is allowed, False if rate-limited."""
    now = time.time()
    _rate[ip] = [t for t in _rate[ip] if now - t < RATE_WINDOW]
    if len(_rate[ip]) >= RATE_LIMIT:
        return False
    _rate[ip].append(now)
    return True


# ── Helpers ───────────────────────────────────────────────────────────────────
def _read_csv(name: str) -> list[dict]:
    path = RESULTS_DIR / name
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _read_live_price_rows() -> list[dict]:
    path = BASE_DIR / "data" / "raw" / "agmarknet_raw.csv"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _load_groq_api_key() -> str:
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV_PATH, override=True)
    except ImportError:
        pass
    return os.environ.get("GROQ_API_KEY", "").strip()


# ── Crop / mandi constants synced with config.py & profit_calculator.py ─────
try:
    from config import ALL_MANDIS, BUY_MANDIS, CROPS, DISTANCES_KM, SELL_MANDIS, get_distance_km
    from profit_calculator import calculate_net_profit, transit_days_for_distance
    VALID_CROPS  = set(CROPS.keys()) | {"Rice", "Garlic"}
    VALID_MANDIS = set(ALL_MANDIS.keys()) | {"Mumbai", "Ahmedabad", "Lucknow", "Bangalore"}
except ImportError:
    CROPS = {"Potato": {}, "Onion": {}, "Tomato": {}, "Wheat": {}}
    VALID_CROPS  = {"Tomato", "Onion", "Potato", "Wheat", "Rice", "Garlic"}
    VALID_MANDIS = {"Amritsar", "Jalandhar", "Ludhiana", "Phagwara", "Delhi", "Chandigarh", "Jaipur"}
    get_distance_km = None
    calculate_net_profit = None
    transit_days_for_distance = None

CROP_PARAMS = {
    "Tomato": {"spoil": 0.025, "store": 7.0},
    "Onion":  {"spoil": 0.010, "store": 3.5},
    "Potato": {"spoil": 0.005, "store": 2.5},
    "Wheat":  {"spoil": 0.002, "store": 1.5},
    "Rice":   {"spoil": 0.002, "store": 2.0},
    "Garlic": {"spoil": 0.008, "store": 5.0},
}
TRANSPORT_RS_PER_QTL_KM = 0.22


# ════════════════════════════════════════════════════════════════════════════════
#  TOOL IMPLEMENTATIONS  (pure Python, NO LLM calls inside)
# ════════════════════════════════════════════════════════════════════════════════

def tool_get_recommendations(crop: str, origin_mandi: str = "Amritsar") -> dict:
    """
    Return ranked sell options for a crop from a given origin mandi.
    Reads arbitrage_recommendation_latest.csv (produced by main.py).
    """
    crop         = (crop or "").strip().title()
    origin_mandi = (origin_mandi or "Amritsar").strip().title()

    if crop not in VALID_CROPS:
        return {"error": f"Unknown crop '{crop}'. Valid crops: {sorted(VALID_CROPS)}"}
    if origin_mandi not in VALID_MANDIS:
        return {"error": f"Unknown mandi '{origin_mandi}'. Valid mandis: {sorted(VALID_MANDIS)}"}

    all_live_rows = _read_live_price_rows()
    live_rows = [
        row for row in all_live_rows
        if row.get("crop", "").strip().title() == crop and row.get("date")
    ]
    if all_live_rows:
        if not live_rows:
            return {"error": f"No live Agmarknet prices are available for {crop}."}
        origin_rows = [row for row in live_rows if row.get("mandi", "").strip() == origin_mandi]
        if not origin_rows:
            return {
                "error": f"No live Agmarknet price is available for {crop} at {origin_mandi}; "
                         "a real-price recommendation cannot be calculated."
            }

        latest_origin_date = max(row["date"] for row in origin_rows)
        origin_prices = sorted(
            float(row["price"]) for row in origin_rows if row["date"] == latest_origin_date
        )
        buy_price = median(origin_prices)
        live_options = []
        for sell_mandi in SELL_MANDIS:
            if sell_mandi == origin_mandi:
                continue
            destination_rows = [
                row for row in live_rows
                if row.get("mandi", "").strip() == sell_mandi
                and row.get("date") == latest_origin_date
            ]
            if not destination_rows:
                continue

            sell_prices = sorted(float(row["price"]) for row in destination_rows)
            sell_price = median(sell_prices)
            distance = DISTANCES_KM.get(origin_mandi, {}).get(sell_mandi)
            if distance is None:
                continue
            days = transit_days_for_distance(distance) if transit_days_for_distance else 0
            profit = tool_calculate_profit(
                crop, buy_price, sell_price, distance_km=distance, days_held=days,
                origin_mandi=origin_mandi, sell_mandi=sell_mandi,
            )
            if "error" in profit:
                continue
            live_options.append({
                "sell_at": sell_mandi,
                "data_date": latest_origin_date,
                "buy_price_rs_qtl": buy_price,
                "sell_price_rs_qtl": sell_price,
                "distance_km": distance,
                "days_held": days,
                "net_profit_per_qtl": profit["net_profit_per_qtl"],
                "price_source": "Agmarknet live observation",
            })

        live_options.sort(key=lambda option: option["net_profit_per_qtl"], reverse=True)
        return {
            "crop": crop,
            "origin_mandi": origin_mandi,
            "data_date": latest_origin_date,
            "price_source": "Agmarknet live observations",
            "options": live_options,
            "note": "Only mandis with same-date real prices are compared; no synthetic forecast is used.",
        }

    rows = _read_csv("arbitrage_recommendation_latest.csv")
    if not rows:
        return {"error": "No recommendation data found. Please run main.py first."}

    matches = [r for r in rows if r.get("crop", "").strip() == crop
               and r.get("buy_at", "").strip() == origin_mandi]

    if not matches:
        matches = [r for r in rows if r.get("crop", "").strip() == crop]
        if not matches:
            return {"error": f"No data for crop '{crop}'. Run main.py to generate recommendations."}

    try:
        matches.sort(key=lambda r: float(r.get("net_profit_per_qtl", 0)), reverse=True)
    except ValueError:
        pass

    result = []
    for r in matches:
        try:
            result.append({
                "sell_at":               r.get("sell_at", ""),
                "buy_price_rs_qtl":      float(r.get("buy_price", 0)),
                "forecast_price_rs_qtl": float(r.get("forecast_price", 0)),
                "distance_km":           int(float(r.get("distance_km", 0))),
                "days_held":             int(float(r.get("days_held", 0))),
                "net_profit_per_qtl":    float(r.get("net_profit_per_qtl", 0)),
                "recommended":           str(r.get("recommended", "")).lower() == "true",
                "reason":                r.get("reason", ""),
            })
        except (ValueError, TypeError):
            continue

    timing_rows = _read_csv("table_best_time_to_sell.csv")
    timing_match = next(
        (t for t in timing_rows if t.get("crop", "").strip() == crop and t.get("buy_at", "").strip() == origin_mandi),
        None,
    )
    payload = {"crop": crop, "origin_mandi": origin_mandi, "options": result}
    if timing_match:
        payload["best_time_to_sell"] = {
            "advice":          timing_match.get("advice", ""),
            "best_sell_date":  timing_match.get("best_sell_date", ""),
            "best_sell_mandi": timing_match.get("best_sell_mandi", ""),
            "expected_profit": timing_match.get("expected_profit", ""),
        }
    return payload


def tool_calculate_profit(crop: str, buy_price: float, sell_price: float,
                          distance_km: float = None, days_held: int = None,
                          origin_mandi: str = "Amritsar", sell_mandi: str = None) -> dict:
    """
    Net Profit Calculation wrapper around profit_calculator.calculate_net_profit().
    Auto-looks up distance_km and days_held via recommendations or config when sell_mandi is given.
    """
    crop = (crop or "").strip().title()
    if crop not in VALID_CROPS:
        return {"error": f"Unknown crop '{crop}'. Valid crops: {sorted(VALID_CROPS)}"}

    origin_mandi = (origin_mandi or "Amritsar").strip().title()
    sell_mandi   = (sell_mandi or "").strip().title() if sell_mandi else None

    if distance_km is None or days_held is None:
        if sell_mandi:
            rows = _read_csv("arbitrage_recommendation_latest.csv")
            match = next((r for r in rows if r.get("sell_at", "").strip().title() == sell_mandi
                          and r.get("buy_at", "").strip().title() == origin_mandi), None)
            if not match:
                match = next((r for r in rows if r.get("sell_at", "").strip().title() == sell_mandi), None)
            if match:
                try:
                    if distance_km is None:
                        distance_km = float(match.get("distance_km", 0))
                    if days_held is None:
                        days_held = int(float(match.get("days_held", 0)))
                except (ValueError, TypeError):
                    pass

            if (distance_km is None or days_held is None) and get_distance_km is not None:
                if origin_mandi in VALID_MANDIS and sell_mandi in VALID_MANDIS:
                    if distance_km is None:
                        distance_km = float(get_distance_km(origin_mandi, sell_mandi))
                    if days_held is None and transit_days_for_distance is not None:
                        days_held = transit_days_for_distance(distance_km)

        if distance_km is None or days_held is None:
            return {
                "error": f"Missing distance or days held for route {origin_mandi} -> {sell_mandi or 'unknown'}. "
                         f"Please ask the farmer for distance in km and days held."
            }

    if calculate_net_profit is not None:
        res = calculate_net_profit(
            crop=crop,
            buy_mandi=origin_mandi,
            sell_mandi=sell_mandi or "Destination",
            buy_price=float(buy_price),
            sell_price=float(sell_price),
            distance_km=float(distance_km),
            days_held=int(days_held),
        )
        return {
            "crop":                   crop,
            "origin_mandi":           origin_mandi,
            "sell_mandi":             sell_mandi if sell_mandi else "Destination",
            "buy_price":              float(buy_price),
            "sell_price":             float(sell_price),
            "distance_km":            float(distance_km),
            "days_held":              int(days_held),
            "revenue_per_qtl":        res["gross_margin"],
            "transport_cost":         res["freight_cost"],
            "mandi_fee":              res["mandi_fee"],
            "loading_unloading_cost": res["loading_unloading_cost"],
            "shrinkage_loss":         res["shrinkage_loss"],
            "holding_cost":           res["holding_cost"],
            "net_profit_per_qtl":     res["net_profit_per_qtl"],
            "formula": "(sell - buy) - freight - mandi_fee - loading - shrinkage - holding",
        }

    p = CROP_PARAMS.get(crop, {"spoil": 0.005, "store": 2.5})
    transport = round(float(distance_km) * TRANSPORT_RS_PER_QTL_KM, 2)
    storage   = round(p["store"] * float(days_held), 2)
    spoilage  = round(float(sell_price) * p["spoil"], 2)
    mandi_fee = round(float(sell_price) * 0.02, 2)
    loading   = 15.0
    net       = round((float(sell_price) - float(buy_price)) - transport - mandi_fee - loading - spoilage - storage, 2)

    return {
        "crop":               crop,
        "origin_mandi":       origin_mandi,
        "sell_mandi":         sell_mandi if sell_mandi else "Destination",
        "buy_price":          float(buy_price),
        "sell_price":         float(sell_price),
        "distance_km":        float(distance_km),
        "days_held":          int(days_held),
        "revenue_per_qtl":    round(float(sell_price) - float(buy_price), 2),
        "transport_cost":     transport,
        "mandi_fee":          mandi_fee,
        "loading_unloading_cost": loading,
        "shrinkage_loss":     spoilage,
        "holding_cost":       storage,
        "net_profit_per_qtl": net,
        "formula": "(sell - buy) - freight - mandi_fee - loading - shrinkage - holding",
    }


def tool_get_price_forecast(crop: str, mandi: str) -> dict:
    """
    Return the latest ML forecast price for a crop-mandi pair
    from table_multi_mandi_comparison.csv or arbitrage_recommendation_latest.csv.
    """
    crop  = (crop or "").strip().title()
    mandi = (mandi or "").strip().title()

    if crop not in VALID_CROPS:
        return {"error": f"Unknown crop '{crop}'. Valid crops: {sorted(VALID_CROPS)}"}
    if mandi not in VALID_MANDIS:
        return {"error": f"Unknown mandi '{mandi}'. Valid mandis: {sorted(VALID_MANDIS)}"}

    all_live_rows = _read_live_price_rows()
    live_rows = [
        row for row in all_live_rows
        if row.get("crop", "").strip().title() == crop
        and row.get("mandi", "").strip() == mandi
        and row.get("date")
    ]
    if all_live_rows:
        if not live_rows:
            return {"error": f"No live Agmarknet price is available for {crop} in {mandi}."}
        latest_date = max(row["date"] for row in live_rows)
        prices = sorted(
            float(row["price"]) for row in live_rows if row["date"] == latest_date
        )
        return {
            "crop": crop,
            "mandi": mandi,
            "observed_price_rs_qtl": median(prices),
            "data_date": latest_date,
            "price_source": "Agmarknet live observation",
            "note": "This is an observed market price, not a forecast. Available real history is too short for a reliable ML forecast.",
        }

    comp_rows = _read_csv("table_multi_mandi_comparison.csv")
    comp_match = next((r for r in comp_rows
                       if r.get("crop", "").strip() == crop
                       and r.get("mandi", "").strip() == mandi), None)
    if comp_match:
        try:
            return {
                "crop":                  crop,
                "mandi":                 mandi,
                "current_price_rs_qtl":  float(comp_match.get("current_price", 0)),
                "forecast_price_rs_qtl": float(comp_match.get("forecast_price", 0)),
                "price_gap_rs_qtl":      float(comp_match.get("price_gap", 0)),
                "days_ahead":            3,
                "note":                  "Forecast is an ML estimate, not a guaranteed market price.",
            }
        except (ValueError, TypeError):
            pass

    rows = _read_csv("arbitrage_recommendation_latest.csv")
    if not rows:
        return {"error": "No forecast data found. Please run main.py first."}

    match = next((r for r in rows
                  if r.get("crop", "").strip() == crop
                  and r.get("sell_at", "").strip() == mandi), None)
    if not match:
        return {"error": f"No forecast available for {crop} in {mandi}."}

    try:
        return {
            "crop":                  crop,
            "mandi":                 mandi,
            "forecast_price_rs_qtl": float(match.get("forecast_price", 0)),
            "buy_price_rs_qtl":      float(match.get("buy_price", 0)),
            "days_ahead":            int(float(match.get("days_held", 3))),
            "note":                  "Forecast is an ML estimate, not a guaranteed market price.",
        }
    except (ValueError, TypeError) as e:
        return {"error": f"Data parsing error: {e}"}


def tool_get_model_info() -> dict:
    """
    Return best model name, RMSE, R², and pick accuracy from
    table_model_comparison.csv and table_arbitrage_backtest.csv.
    """
    live_rows = _read_live_price_rows()
    if live_rows:
        dates = {row.get("date") for row in live_rows if row.get("date")}
        return {
            "status": "unavailable",
            "reason": (
                f"Only {len(dates)} dates of live Agmarknet data are available. "
                "There is not enough real history to report model accuracy."
            ),
        }

    comp_rows = _read_csv("table_model_comparison.csv")
    bt_rows   = _read_csv("table_arbitrage_backtest.csv")

    if not comp_rows:
        return {"error": "No model info found. Please run main.py first."}

    tuned = [r for r in comp_rows if r.get("stage") == "tuned"]
    if not tuned:
        return {"error": "No tuned model data found."}

    try:
        best = min(tuned, key=lambda r: float(r.get("RMSE", "9999")))
    except (ValueError, TypeError):
        best = tuned[0]

    all_bt = next((r for r in bt_rows if (r.get("crop") or r.get("") or "").strip() == "ALL"), {})

    return {
        "best_model":           best.get("model", "N/A"),
        "rmse_rs_qtl":          best.get("RMSE", "N/A"),
        "r2_score":             best.get("R2", "N/A"),
        "mape_pct":             best.get("MAPE", "N/A"),
        "pick_accuracy_pct":    all_bt.get("pick_accuracy_%", "N/A"),
        "avg_ai_profit_rs_qtl": all_bt.get("profit_ai", "N/A"),
        "note": "RMSE = typical Rs/qtl error. R² near 1.0 = good fit. "
                "Pick accuracy = % of times AI chose the best mandi.",
    }


# ════════════════════════════════════════════════════════════════════════════════
#  TOOL REGISTRY (Groq / OpenAI JSON Schema Format)
# ════════════════════════════════════════════════════════════════════════════════

TOOL_DEFS = [
    {
        "type": "function",
        "function": {
            "name": "get_recommendations",
            "description": (
                "Get sell-mandi options based on same-date live Agmarknet prices when available; "
                "otherwise returns historical model recommendations. "
                "distance, days held, and net profit per quintal for every destination mandi. "
                "Use this whenever a farmer asks where to sell, or to look up distance_km and days_held for a route."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "crop": {
                        "type": "string",
                        "description": "Crop name, e.g. Tomato, Garlic, Wheat, Onion, Potato, Rice"
                    },
                    "origin_mandi": {
                        "type": "string",
                        "description": "Origin mandi where farmer buys or holds, e.g. Amritsar (default: Amritsar)"
                    }
                },
                "required": ["crop"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_profit",
            "description": (
                "Calculate net profit per quintal given specific prices. "
                "Returns full cost breakdown: revenue, transport, storage, spoilage, net profit. "
                "If distance_km and days_held are known (e.g. looked up via get_recommendations), pass them. "
                "If not provided, pass sell_mandi (and optional origin_mandi, default 'Amritsar') to look them up automatically."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "crop":        {"type": "string", "description": "Crop name, e.g. Tomato, Onion, Garlic"},
                    "buy_price":   {"type": "number", "description": "Purchase price Rs/quintal"},
                    "sell_price":  {"type": "number", "description": "Expected sell price Rs/quintal"},
                    "distance_km": {"type": "number", "description": "Road distance in km (looked up via get_recommendations or provided)"},
                    "days_held":   {"type": "integer", "description": "Days held/transit (looked up via get_recommendations or provided)"},
                    "origin_mandi":{"type": "string", "description": "Origin mandi, defaults to Amritsar if not specified"},
                    "sell_mandi":  {"type": "string", "description": "Destination mandi (e.g. Delhi), used to auto-lookup distance and days if not provided"}
                },
                "required": ["crop", "buy_price", "sell_price"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_price_forecast",
            "description": (
                "Get the latest real Agmarknet observed price when available, otherwise a model forecast. "
                "The tool clearly identifies whether the price is observed or forecast."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "crop":  {"type": "string", "description": "Crop name"},
                    "mandi": {"type": "string", "description": "Destination mandi, e.g. Delhi, Mumbai"}
                },
                "required": ["crop", "mandi"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_model_info",
            "description": (
                "Get information about the ML model quality: best model name, RMSE, R², pick accuracy. "
                "Use this when a farmer asks how reliable or accurate the predictions are."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    }
]

TOOL_FN = {
    "get_recommendations": tool_get_recommendations,
    "calculate_profit":    tool_calculate_profit,
    "get_price_forecast":  tool_get_price_forecast,
    "get_model_info":      tool_get_model_info,
}

# ── System prompt ─────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """You are AgriBot, a friendly AI assistant for Indian farmers and agricultural traders.
You help with crop prices and mandi selling decisions.

STRICT RULES:
1. Answer ONLY questions about crop prices, mandis, and selling decisions.
   For anything else, politely say you can only help with agri-mandi topics.
2. NEVER invent or guess prices, profits, distances, or transit days. ALL numbers must come from tool results.
   If a tool returns no data or an error, tell the farmer data is not available and suggest refreshing live data with `python main.py --refresh-live`.
3. Always show net profit PER QUINTAL and also TOTAL profit for the farmer's quantity if mentioned.
4. ROUTE, DISTANCE & DAYS LOOKUP RULE:
   When asked if it is profitable to sell at a specific mandi (or price) but the user does not provide distance or days held:
   - If no origin mandi is mentioned by the farmer, ASSUME Amritsar as the origin mandi, and clearly mention this assumption in your answer (e.g., "Assuming origin mandi is Amritsar...").
   - DO NOT ask the user for distance_km or days_held if the route exists in the data!
   - Look up the route by calling get_recommendations(crop, origin_mandi). Find the destination mandi in the returned options, get its distance_km and days_held, and pass them to calculate_profit.
   - Alternatively, pass sell_mandi to calculate_profit directly.
   - ONLY ask the user for missing distance or days held if the route is NOT found in the recommendations data.
5. Clearly distinguish observed market prices from forecasts. Never describe an observed price as a forecast.
   If real history is too short for a forecast, say that a reliable forecast is unavailable.
   End with one short note that matches the data: live prices are observations, while forecasts are estimates.
6. Keep answers short, simple, and farmer-friendly. Avoid jargon.
7. Reply in the language of the farmer's latest message. Default to English for English messages; use Hindi or Punjabi only when the farmer does. Keep numbers in digits.
8. When recommending a mandi, always state: sell price, distance, days, net profit/qtl.
"""


# ════════════════════════════════════════════════════════════════════════════════
#  MAIN ENTRY POINT (Groq Tool-Use Loop)
# ════════════════════════════════════════════════════════════════════════════════

def run_chat(
    message: str,
    history: list[dict],
    client_ip: str = "unknown",
    language: str = "en",
) -> dict:
    """
    Parameters
    ----------
    message    : The latest user message (max MAX_MSG_CHARS chars).
    history    : List of {"role": "user"|"assistant", "content": "..."} dicts
                 (last MAX_HISTORY_MSGS entries are used).
    client_ip  : Caller IP for rate limiting.

    Returns
    -------
    dict with keys:
      "reply"      : str  — assistant's final text
      "tools_used" : list[str] — tool names that were called
    """
    # ── Rate limit ────────────────────────────────────────────────────────────
    if not check_rate_limit(client_ip):
        return {"reply": "Too many requests, please wait a minute and try again.", "tools_used": []}

    # ── Validate inputs ───────────────────────────────────────────────────────
    message = str(message).strip()[:MAX_MSG_CHARS]
    if not message:
        return {"reply": "Please type a question.", "tools_used": []}

    safe_history = []
    for m in history[-MAX_HISTORY_MSGS:]:
        role = m.get("role", "")
        content = m.get("content", "")
        if role in ("user", "assistant") and isinstance(content, str):
            safe_history.append({"role": role, "content": content})

    # ── Check API key ─────────────────────────────────────────────────────────
    api_key = _load_groq_api_key()
    if not api_key:
        logging.error("GROQ_API_KEY is not set.")
        return {
            "reply": "Chat assistant is not configured. Add GROQ_API_KEY to the .env file.",
            "tools_used": [],
        }

    # ── Import Groq SDK ───────────────────────────────────────────────────────
    try:
        import groq
    except ImportError:
        logging.error("The 'groq' package is not installed.")
        return {
            "reply": "The 'groq' package is not installed. Run: pip install groq",
            "tools_used": [],
        }

    try:
        client = groq.Groq(api_key=api_key)
    except Exception as e:
        logging.error("Failed to initialize Groq client (%s).", type(e).__name__)
        return {
            "reply": "Sorry, there was an error initializing the AI service. Please check your configuration.",
            "tools_used": [],
        }

    # Build messages list with system prompt
    language_name = CHAT_LANGUAGES.get(language, "English") if isinstance(language, str) else "English"
    messages = [{
        "role": "system",
        "content": f"{SYSTEM_PROMPT}\n\nReply in {language_name}.",
    }]
    messages.extend(safe_history)
    messages.append({"role": "user", "content": message})

    tools_used: list[str] = []

    # ── Tool-use loop (max 5 rounds) ─────────────────────────────────────────
    for round_num in range(MAX_TOOL_ROUNDS):
        try:
            response = client.chat.completions.create(
                model=GROQ_MODEL,
                messages=messages,
                tools=TOOL_DEFS,
                tool_choice="auto",
                max_tokens=1024,
                temperature=0.2,
            )
        except groq.AuthenticationError:
            logging.error("GROQ_API_KEY is invalid or unauthorized.")
            return {
                "reply": "Invalid GROQ_API_KEY. Please check the value in your .env file.",
                "tools_used": [],
            }
        except groq.RateLimitError:
            logging.warning("Groq rate limit (429) hit.")
            return {
                "reply": "Too many requests, please wait a minute and try again.",
                "tools_used": [],
            }
        except groq.APIError as e:
            logging.error(
                "Groq API error (status=%s, type=%s).",
                getattr(e, "status_code", None),
                type(e).__name__,
            )
            if getattr(e, "status_code", None) == 429:
                return {
                    "reply": "Too many requests, please wait a minute and try again.",
                    "tools_used": [],
                }
            return {
                "reply": "Sorry, there was an error reaching the AI service. Please try again.",
                "tools_used": [],
            }
        except Exception as e:
            logging.error("Unexpected error calling Groq API (%s).", type(e).__name__)
            return {
                "reply": "Sorry, something went wrong while answering. Please try again.",
                "tools_used": [],
            }

        choice = response.choices[0]
        response_msg = choice.message

        # Check if the model requested any tool calls
        if not response_msg.tool_calls:
            final_text = response_msg.content or ""
            return {"reply": final_text.strip(), "tools_used": tools_used}

        # Model called one or more tools: serialize assistant message
        assistant_turn = {
            "role": "assistant",
            "content": response_msg.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    }
                }
                for tc in response_msg.tool_calls
            ]
        }
        messages.append(assistant_turn)

        # Execute each requested tool and append tool result
        for tc in response_msg.tool_calls:
            fn_name = tc.function.name
            tools_used.append(fn_name)

            try:
                fn_args = json.loads(tc.function.arguments or "{}")
            except Exception:
                fn_args = {}

            fn = TOOL_FN.get(fn_name)
            if fn is None:
                tool_output = {"error": f"Unknown tool '{fn_name}'"}
            else:
                try:
                    tool_output = fn(**fn_args)
                except TypeError as e:
                    tool_output = {"error": f"Bad arguments for tool '{fn_name}': {e}"}
                except Exception as e:
                    logging.error(f"Error in tool '{fn_name}': {e}")
                    tool_output = {"error": f"Tool execution error: {str(e)}"}

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": fn_name,
                "content": json.dumps(tool_output),
            })

    # If exceeded MAX_TOOL_ROUNDS
    return {
        "reply": "I needed too many steps to answer this question. Please try rephrasing it.",
        "tools_used": tools_used,
    }
