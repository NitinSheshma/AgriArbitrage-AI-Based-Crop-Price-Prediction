"""Mandi Advisor pages for the AgriArbitrage dashboard.

Adds five pages and their JSON API to dashboard.py's http.server, backed by the
`arbitrage` package (forecast models, planner, pooling, sowing, market data):

    /sell   where and when to sell          POST /api/recommend, /api/advisor/chat
    /store  store or sell, staged sale      POST /api/store-plan
    /pool   share a truck                   /api/pool/requests|request|plan|demo
    /map    India market map and explorer   GET  /api/market/snapshot|compare|region
    /sow    what to sow                     POST /api/sow, /api/sow/save
    shared: GET /api/meta, files under /static/

Errors are returned as {"detail": ..., "error": ...}; the pages read "detail".
"""
import json
import logging
import mimetypes
import random
import threading
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs

STATIC_DIR = Path(__file__).resolve().parent / "arbitrage" / "static"
PAGES = {"/sell": "index.html", "/store": "store.html", "/pool": "pool.html",
         "/map": "map.html", "/sow": "sow.html"}
API_PREFIXES = ("/api/meta", "/api/recommend", "/api/advisor/", "/api/alerts", "/api/store-plan",
                "/api/sow", "/api/pool/", "/api/market/")
MAX_BODY = 64 * 1024

DEMO_NAMES = ["Ramesh", "Sunita", "Ganesh", "Vijay", "Asha", "Kiran", "Mohan", "Lata",
              "Raju", "Anil", "Meena", "Suresh"]

_init_lock = threading.Lock()
_initialised = False


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def handles(path):
    """True if this module serves the path."""
    return (path in PAGES or path.rstrip("/") in PAGES or path.startswith("/static/")
            or any(path == p.rstrip("/") or path.startswith(p) for p in API_PREFIXES))


def _ensure_init():
    """Create the pooling/sowing tables on first use (the DB is shared with the models)."""
    global _initialised
    if _initialised:
        return
    with _init_lock:
        if not _initialised:
            from arbitrage import db
            db.init_db()
            _initialised = True


def start_background_warmup():
    """Load the common crops' models in the background so the first clicks are fast."""
    def run():
        try:
            _ensure_init()
            from arbitrage import service
            service.warm_up()
        except Exception as error:     # the pages still work; models load on first use
            logging.warning("Mandi Advisor warm-up skipped: %s", error)
    threading.Thread(target=run, daemon=True).start()


# ----------------------------------------------------------------- HTTP plumbing
def _send_bytes(h, body, content_type, status=200, cache="no-store"):
    h.send_response(status)
    h.send_header("Content-Type", content_type)
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", cache)
    h.end_headers()
    h.wfile.write(body)


def _read_json(h):
    try:
        length = int(h.headers.get("Content-Length", 0) or 0)
    except ValueError:
        raise ApiError("Invalid Content-Length")
    if length < 0 or length > MAX_BODY:
        raise ApiError("Request body is too large", 413)
    if length == 0:
        return {}
    try:
        body = json.loads(h.rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError("Request body must be JSON")
    if not isinstance(body, dict):
        raise ApiError("Request body must be a JSON object")
    return body


def _num(d, key, default=None, required=False, kind=float):
    v = d.get(key, default)
    if v is None or v == "":
        if required:
            raise ApiError(f"'{key}' is required")
        return default
    try:
        return kind(v)
    except (TypeError, ValueError):
        raise ApiError(f"'{key}' must be a number")


def _str(d, key, default=None, required=False):
    v = d.get(key, default)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ApiError(f"'{key}' is required")
        return default
    return str(v).strip()


def _bool(d, key, default=False):
    v = d.get(key, default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def dispatch(h, method, parsed, path):
    """Serve one request. `h` is the dashboard's BaseHTTPRequestHandler."""
    if path.startswith("/static/"):
        return _static(h, path)

    page = PAGES.get(path) or PAGES.get(path.rstrip("/"))
    if page:
        return _send_bytes(h, (STATIC_DIR / page).read_bytes(), "text/html; charset=utf-8")

    if method in ("POST", "DELETE") and not h._origin_matches_host():
        return h.send_json({"detail": "Cross-origin requests are not allowed.",
                            "error": "Cross-origin requests are not allowed."}, status=403)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    try:
        body = _read_json(h) if method == "POST" else {}
        _ensure_init()
        result = _route(method, path, query, body)
    except ApiError as e:
        return h.send_json({"detail": str(e), "error": str(e)}, status=e.status)
    except ValueError as e:              # the arbitrage package reports bad input this way
        return h.send_json({"detail": str(e), "error": str(e)}, status=400)
    except Exception:
        logging.exception("Mandi Advisor %s %s failed", method, path)
        msg = "Something went wrong on the server. Please try again."
        return h.send_json({"detail": msg, "error": msg}, status=500)
    h.send_json(result)


def _static(h, path):
    name = path[len("/static/"):]
    file_path = (STATIC_DIR / name).resolve()
    if STATIC_DIR.resolve() not in file_path.parents or not file_path.is_file():
        return h.send_error(404)
    ct = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    if ct.startswith("text/") or ct.endswith("javascript"):
        ct += "; charset=utf-8"
    _send_bytes(h, file_path.read_bytes(), ct, cache="no-cache")


# ---------------------------------------------------------------------- routing
def _route(method, path, q, b):
    routes = {
        ("GET", "/api/meta"): lambda: meta(q.get("lang", "en")),
        ("POST", "/api/recommend"): lambda: recommend(b),
        ("POST", "/api/advisor/chat"): lambda: chat(b),
        ("GET", "/api/alerts"): lambda: alerts(q),
        ("GET", "/api/market/snapshot"): lambda: market_snapshot(q),
        ("GET", "/api/market/compare"): lambda: market_compare(q),
        ("GET", "/api/market/region"): lambda: market_region(q),
        ("POST", "/api/store-plan"): lambda: store_plan(b),
        ("POST", "/api/sow"): lambda: sow(b),
        ("POST", "/api/sow/save"): lambda: sow_save(b),
        ("GET", "/api/pool/requests"): lambda: pool_requests(q),
        ("POST", "/api/pool/request"): lambda: pool_add(b),
        ("POST", "/api/pool/plan"): lambda: pool_plan(b),
        ("POST", "/api/pool/demo"): lambda: pool_demo(q),
    }
    fn = routes.get((method, path))
    if fn:
        return fn()
    if method == "DELETE" and path.startswith("/api/pool/request/"):
        return pool_delete(path.rsplit("/", 1)[1])
    raise ApiError("Not found", 404)


# ---------------------------------------------------------------------- handlers
def meta(lang):
    from arbitrage.advice import crop_label
    from arbitrage.config import (CATEGORIES, CROPS, END_DATE, LANGUAGES, MANDIS, ORIGINS,
                                  REGION_CROPS, REGION_INFO, crop_extra)
    return {"crops": [{"key": c, "label": crop_label(c, lang), "group": v[0],
                       "category": crop_extra(c)["category"]} for c, v in CROPS.items()],
            "categories": CATEGORIES,
            "origins": {r: list(p) for r, p in ORIGINS.items()},
            "mandis": {r: [m[0] for m in ms] for r, ms in MANDIS.items()},
            "regions": {r: {**REGION_INFO[r], "crops": REGION_CROPS[r],
                            "origins": list(ORIGINS[r]), "mandis": [m[0] for m in MANDIS[r]]}
                        for r in MANDIS},
            "as_of": END_DATE, "languages": LANGUAGES}


def recommend(b):
    from arbitrage import service
    return service.recommend(_str(b, "crop", required=True), _num(b, "quantity", required=True),
                             _str(b, "location"), _num(b, "lat"), _num(b, "lon"),
                             _str(b, "lang", "en"))


def chat(b):
    from arbitrage import service
    message = _str(b, "message", "")[:500]
    lang = _str(b, "lang", "en")
    p = service.parse_chat(message)
    if not p["crop"] or not (p["location"] or b.get("location")):
        g = service.gemini_parse(message)
        p = {k: p.get(k) or g.get(k) for k in ("crop", "quantity", "location")}
    p["location"] = p["location"] or _str(b, "location")
    p["quantity"] = p["quantity"] or _num(b, "quantity") or 10
    if not p["crop"] or not p["location"]:
        return {"reply": None, "need": [k for k in ("crop", "location") if not p[k]], "parsed": p}
    try:
        r = service.recommend(p["crop"], float(p["quantity"]), p["location"], lang=lang)
    except ValueError as e:
        return {"reply": str(e), "parsed": p}
    return {"reply": r["advice"], "parsed": p, "result": r}


def alerts(q):
    from arbitrage import service
    r = service.recommend(_str(q, "crop", required=True), _num(q, "quantity", 10),
                          _str(q, "location", required=True), lang=_str(q, "lang", "en"), log=False)
    return {"alerts": r["alerts"], "as_of": r["as_of"]}


def _crop(q):
    from arbitrage import service
    return service.check_crop(_str(q, "crop", required=True))


def market_snapshot(q):
    from arbitrage import market
    return market.snapshot(_crop(q))


def market_compare(q):
    from arbitrage import market
    return market.compare(_crop(q), max(30, min(_num(q, "days", 180, kind=int), 720)))


def market_region(q):
    from arbitrage import market
    return market.region_board(_region(_str(q, "region", required=True)))


def _region(region):
    from arbitrage.config import MANDIS
    if region not in MANDIS:
        raise ApiError(f"Unknown region '{region}'")
    return region


def store_plan(b):
    from arbitrage import planner, service
    from arbitrage.config import END_DATE, REGION_INFO, crop_extra
    quantity = _num(b, "quantity", required=True)
    if quantity <= 0:
        raise ApiError("Quantity must be positive (quintals)")
    region, origin, lat, lon = service.resolve_origin(_str(b, "location"), _num(b, "lat"),
                                                      _num(b, "lon"))
    crop = service.check_crop(_str(b, "crop", required=True), region)
    dist = service.distances(region, origin, lat, lon)
    r = planner.plan(crop, quantity, region, dist, interest_pct=_num(b, "interest_pct", 9.0))
    return {**r, "crop": crop, "quantity": quantity, "origin": origin, "region": region,
            "region_label": REGION_INFO[region]["label"], "as_of": END_DATE,
            "extra": crop_extra(crop)}


def sow(b):
    from arbitrage import service, sowing
    from arbitrage.config import END_DATE, REGION_INFO
    region, origin, lat, lon = service.resolve_origin(_str(b, "location"), _num(b, "lat"),
                                                      _num(b, "lon"))
    dist = service.distances(region, origin, lat, lon)
    km = min(v[0] for v in dist.values())
    r = sowing.advise(region, km, acres=max(_num(b, "acres", 1.0), 0.1),
                      sow_month=_num(b, "sow_month", kind=int),
                      irrigated=_bool(b, "irrigated", True), msp_access=_bool(b, "msp_access"))
    return {**r, "origin": origin, "region_label": REGION_INFO[region]["label"],
            "km_to_mandi": km, "as_of": END_DATE}


def sow_save(b):
    from arbitrage import service, sowing
    region, origin, _, _ = service.resolve_origin(_str(b, "location", required=True))
    crop = service.check_crop(_str(b, "crop", required=True), region)
    month = _num(b, "sow_month", required=True, kind=int)
    if not 1 <= month <= 12:
        raise ApiError("Sowing month must be 1-12")
    sowing.save_plan(region, crop, _num(b, "acres", required=True), month, origin)
    return {"ok": True}


def _sell_dates():
    import pandas as pd
    from arbitrage.config import END_DATE
    t = pd.Timestamp(END_DATE)
    return [(t + timedelta(days=h)).strftime("%Y-%m-%d") for h in range(1, 8)]


def pool_requests(q):
    from arbitrage import db
    sql, args = "SELECT * FROM pool_request WHERE region=?", [_str(q, "region", required=True)]
    if q.get("sell_date"):
        sql += " AND sell_date=?"
        args.append(q["sell_date"])
    rows = db.read_sql(sql + " ORDER BY request_id", tuple(args)).to_dict("records")
    return {"requests": rows, "sell_dates": _sell_dates()}


def pool_add(b):
    from arbitrage import db, service
    region, origin, lat, lon = service.resolve_origin(_str(b, "location", required=True))
    crop = service.check_crop(_str(b, "crop", required=True), region)
    quantity = _num(b, "quantity", required=True)
    if quantity <= 0 or quantity > 100:
        raise ApiError("Quantity must be between 0 and 100 quintal for a shared truck")
    sell_date = _str(b, "sell_date", required=True)
    if sell_date not in _sell_dates():
        raise ApiError("Pick a selling day within the next 7 days")
    name = (_str(b, "name", "Farmer") or "Farmer")[:40]
    with db.connect() as con:
        cur = con.execute("INSERT INTO pool_request (region,name,place,latitude,longitude,crop,"
                          "quantity_qtl,sell_date) VALUES (?,?,?,?,?,?,?,?)",
                          (region, name, origin, lat, lon, crop, quantity, sell_date))
    return {"ok": True, "request_id": cur.lastrowid, "region": region}


def pool_delete(request_id):
    from arbitrage import db
    try:
        rid = int(request_id)
    except ValueError:
        raise ApiError("Invalid request id")
    with db.connect() as con:
        con.execute("DELETE FROM pool_request WHERE request_id=?", (rid,))
    return {"ok": True}


def pool_plan(b):
    import pandas as pd
    from arbitrage import db, pooling, service
    from arbitrage.config import END_DATE, REGION_INFO
    region = _region(_str(b, "region", required=True))
    sell_date = _str(b, "sell_date", required=True)
    if sell_date not in _sell_dates():
        raise ApiError("Pick a selling day within the next 7 days")
    rows = db.read_sql("SELECT * FROM pool_request WHERE region=? AND sell_date=?",
                       (region, sell_date))
    if rows.empty:
        raise ApiError("No requests for that region and day yet")
    h = (pd.Timestamp(sell_date) - pd.Timestamp(END_DATE)).days
    prices = {}
    for crop in rows.crop.unique():
        opts, _ = service.forecast_options(region, crop)
        for r in opts[opts.h == h].itertuples():
            prices[(crop, r.mandi)] = float(r.q50)
    reqs = [dict(id=int(r.request_id), name=r.name, place=r.place, lat=r.latitude,
                 lon=r.longitude, crop=r.crop, qty=float(r.quantity_qtl))
            for r in rows.itertuples()]
    pos, fee = pooling.mandi_positions(region)
    res = pooling.Pooler(reqs, prices, pos, fee).plan()
    return {**res, "region": region, "region_label": REGION_INFO[region]["label"],
            "sell_date": sell_date,
            "prices": {f"{c}|{m}": round(v) for (c, m), v in prices.items()}}


def pool_demo(q):
    """Fill the board with sample requests so the planner can be demonstrated."""
    from arbitrage import db
    from arbitrage.config import CROPS, ORIGINS, REGION_CROPS
    region = _region(_str(q, "region", required=True))
    rnd = random.Random(region)
    date = _str(q, "sell_date") or _sell_dates()[1]
    if date not in _sell_dates():
        raise ApiError("Pick a selling day within the next 7 days")
    basket = [c for c in ("onion", "tomato", "potato") if c in REGION_CROPS[region]]
    local = [c for c in REGION_CROPS[region] if c not in basket and CROPS[c][0] != "stable"]
    crops = (basket + local)[:5] or REGION_CROPS[region][:5]
    places = list(ORIGINS[region])
    with db.connect() as con:
        for i, name in enumerate(DEMO_NAMES[:10]):
            place = places[i % len(places)]
            con.execute("INSERT INTO pool_request (region,name,place,latitude,longitude,crop,"
                        "quantity_qtl,sell_date) VALUES (?,?,?,?,?,?,?,?)",
                        (region, name, place, *ORIGINS[region][place], rnd.choice(crops),
                         float(rnd.choice([3, 4, 5, 6, 8, 10, 12])), date))
    return {"ok": True, "sell_date": date}
