"""
markets.py - UK & US market tracker from Yahoo Finance (chart API, no key).

Routes (behind site password):
  GET  /api/markets                 - all tracked tickers: price, change, sparkline, open/closed
  POST /api/markets/watch           - {"add": "AAPL"} or {"remove": "AAPL"}  (your own extra tickers)

Default list: FTSE 100, FTSE 250, GBP/USD, S&P 500, Nasdaq, Dow, Russell 2000, VIX, DXY.
Extra tickers use Yahoo symbols: AAPL, TSLA, NVDA, LLOY.L, BARC.L, RR.L, etc.
"""
import os
import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import jsonify, request

DEFAULTS = [
    ("UK", "^FTSE", "FTSE 100"),
    ("UK", "^FTMC", "FTSE 250"),
    ("UK", "GBPUSD=X", "GBP/USD"),
    ("US", "^GSPC", "S&P 500"),
    ("US", "^IXIC", "Nasdaq"),
    ("US", "^DJI", "Dow"),
    ("US", "^RUT", "Russell 2000"),
    ("US", "^VIX", "VIX"),
    ("US", "DX-Y.NYB", "DXY"),
]

_base = os.path.dirname(os.getenv("SIGNAL_DB", "")) or os.path.dirname(os.path.abspath(__file__))
WATCH_FILE = os.path.join(_base, "markets_watch.json")
CACHE_SECS = 60

_cache = {}
_lock = threading.Lock()


def _load_watch():
    try:
        with open(WATCH_FILE) as f:
            return [s for s in json.load(f) if isinstance(s, str)]
    except Exception:
        return []


def _save_watch(lst):
    with open(WATCH_FILE, "w") as f:
        json.dump(lst, f)


def _fetch(symbol):
    now = time.time()
    c = _cache.get(symbol)
    if c and now - c["_t"] < CACHE_SECS:
        return c
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}",
                         params={"interval": "5m", "range": "1d", "includePrePost": "false"},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        res = r.json()["chart"]["result"][0]
        meta = res.get("meta", {})
        closes = [x for x in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
                  if x is not None]
        price = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
        is_open = bool(reg) and reg.get("start", 0) <= now <= reg.get("end", 0)
        d = {"symbol": symbol, "price": price, "prev": prev,
             "chg": (price - prev) if (price and prev) else None,
             "chg_pct": ((price - prev) / prev * 100) if (price and prev) else None,
             "currency": meta.get("currency"), "name": meta.get("shortName") or meta.get("longName"),
             "open": is_open, "exchange": meta.get("exchangeName"),
             "spark": [round(x, 4) for x in closes[-78:]], "_t": now}
        with _lock:
            _cache[symbol] = d
        return d
    except Exception as e:
        return c or {"symbol": symbol, "error": str(e)[:120], "_t": now}


def get_all():
    items = [{"group": g, "symbol": s, "label": l, "custom": False} for g, s, l in DEFAULTS]
    items += [{"group": "Watch", "symbol": s, "label": None, "custom": True} for s in _load_watch()]
    with ThreadPoolExecutor(max_workers=8) as ex:
        data = list(ex.map(lambda it: _fetch(it["symbol"]), items))
    out = []
    for it, d in zip(items, data):
        d = {k: v for k, v in d.items() if k != "_t"}
        out.append({**d, **it, "label": it["label"] or d.get("name") or it["symbol"]})
    return out


def init_markets(app, auth=None):
    wrap = auth or (lambda f: f)

    @app.route("/api/markets")
    @wrap
    def api_markets():
        return jsonify({"items": get_all(), "ts": time.time()})

    @app.route("/api/markets/watch", methods=["POST"])
    @wrap
    def api_markets_watch():
        d = request.get_json(silent=True) or {}
        lst = _load_watch()
        if d.get("add"):
            sym = str(d["add"]).strip().upper()[:20]
            if sym and sym not in lst and sym not in [s for _, s, _ in DEFAULTS]:
                test = _fetch(sym)
                if test.get("error") or not test.get("price"):
                    return jsonify({"ok": False, "error": f"Yahoo has no data for {sym}"}), 400
                lst.append(sym)
        if d.get("remove"):
            lst = [s for s in lst if s != str(d["remove"]).strip().upper()]
        _save_watch(lst)
        return jsonify({"ok": True, "watch": lst})
