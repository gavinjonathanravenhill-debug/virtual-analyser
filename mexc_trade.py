"""
mexc_trade.py - MEXC USDT-M futures account control (official OPEN-API).

Env vars (Railway):
  MEXC_API_KEY     - Access Key  (create with View + Order Placing only, NO withdraw)
  MEXC_API_SECRET  - Secret Key

Signing (MEXC futures docs): Signature = HMAC_SHA256(secret, apiKey + Request-Time + paramString)
  GET/DELETE: paramString = business params sorted, joined with &
  POST:       paramString = the exact JSON body string
"""
import os
import time
import json
import hmac
import hashlib
from urllib.parse import urlencode

import requests

BASE = "https://api.mexc.com"
_contracts = {}          # symbol -> contract detail (cached)


class MexcError(Exception):
    pass


def _keys():
    k, s = os.environ.get("MEXC_API_KEY"), os.environ.get("MEXC_API_SECRET")
    if not k or not s:
        raise MexcError("MEXC_API_KEY / MEXC_API_SECRET not set on Railway")
    return k, s


def _sign(key, secret, ts, param_str):
    return hmac.new(secret.encode(), (key + ts + param_str).encode(), hashlib.sha256).hexdigest()


def _private(method, path, params=None, body=None):
    key, secret = _keys()
    ts = str(int(time.time() * 1000))
    headers = {"ApiKey": key, "Request-Time": ts, "Content-Type": "application/json",
               "Recv-Window": "30"}
    url = BASE + path
    if method == "GET":
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        param_str = urlencode(sorted(params.items()))
        headers["Signature"] = _sign(key, secret, ts, param_str)
        r = requests.get(url, params=sorted(params.items()), headers=headers, timeout=10)
    else:
        if isinstance(body, dict):
            body = {k: v for k, v in body.items() if v is not None}
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        headers["Signature"] = _sign(key, secret, ts, body_str)
        r = requests.post(url, data=body_str, headers=headers, timeout=10)
    try:
        j = r.json()
    except Exception:
        raise MexcError(f"HTTP {r.status_code}: {r.text[:200]}")
    if not j.get("success"):
        raise MexcError(f"MEXC error {j.get('code')}: {j.get('message') or j.get('msg') or j}")
    return j.get("data")


def _public(path, params=None):
    r = requests.get(BASE + path, params=params or {}, timeout=10)
    j = r.json()
    if not j.get("success", True):
        raise MexcError(f"MEXC error {j.get('code')}: {j.get('message')}")
    return j.get("data")


# ---------------------------------------------------------------- market ---
def contract(symbol):
    symbol = norm(symbol)
    c = _contracts.get(symbol)
    if not c or time.time() - c["_ts"] > 3600:
        d = _public("/api/v1/contract/detail", {"symbol": symbol})
        if not d:
            raise MexcError(f"Unknown contract {symbol}")
        c = {**d, "_ts": time.time()}
        _contracts[symbol] = c
    return c


def ticker(symbol):
    return _public("/api/v1/contract/ticker", {"symbol": norm(symbol)}) or {}


def norm(symbol):
    s = str(symbol or "").upper().strip().replace("/", "_").replace("-", "_")
    if s and "_" not in s:
        s = s.replace("USDT", "") + "_USDT"
    return s


def usdt_to_vol(symbol, usdt, price):
    """Convert a USDT position size (notional) into whole contract units."""
    c = contract(symbol)
    size = float(c.get("contractSize") or 1)
    unit = float(c.get("volUnit") or 1)
    vol = float(usdt) / (float(price) * size)
    vol = int(vol / unit) * unit
    if vol < float(c.get("minVol") or unit):
        raise MexcError(f"Size too small: minimum is {c.get('minVol')} contracts "
                        f"(~{float(c.get('minVol') or unit) * size * float(price):.2f} USDT)")
    return vol if unit < 1 else int(vol)


# ---------------------------------------------------------------- account ---
def assets():
    return [a for a in (_private("GET", "/api/v1/private/account/assets") or [])
            if float(a.get("equity") or 0) or float(a.get("availableBalance") or 0)]


def positions():
    out = []
    for p in _private("GET", "/api/v1/private/position/open_positions") or []:
        try:
            c = contract(p["symbol"])
            t = ticker(p["symbol"])
            mark = float(t.get("fairPrice") or t.get("lastPrice") or 0)
            size = float(c.get("contractSize") or 1)
            vol = float(p["holdVol"])
            avg = float(p["holdAvgPrice"])
            direction = 1 if p["positionType"] == 1 else -1
            upnl = (mark - avg) * vol * size * direction
            margin = float(p.get("im") or p.get("oim") or 0)
            out.append({**p, "side": "LONG" if direction == 1 else "SHORT", "mark": mark,
                        "notional": mark * vol * size, "upnl": upnl,
                        "roe": (upnl / margin * 100) if margin else None})
        except Exception as e:
            out.append({**p, "error": str(e)})
    return out


def open_orders():
    return _private("GET", "/api/v1/private/order/list/open_orders",
                    {"page_num": 1, "page_size": 100}) or []


def open_tpsl():
    return _private("GET", "/api/v1/private/stoporder/open_orders") or []


# ---------------------------------------------------------------- trading ---
def place_order(symbol, direction, usdt, leverage, order_type="market", price=None,
                open_type=1, sl=None, tp=None):
    """direction: 'long' / 'short'. usdt = position size (notional) in USDT."""
    symbol = norm(symbol)
    t = ticker(symbol)
    last = float(t.get("lastPrice") or 0)
    px = float(price) if order_type == "limit" and price else last
    if not px:
        raise MexcError("No price for " + symbol)
    vol = usdt_to_vol(symbol, usdt, px)
    body = {
        "symbol": symbol, "price": px, "vol": vol, "leverage": int(leverage),
        "side": 1 if direction == "long" else 3,
        "type": 1 if order_type == "limit" else 5,
        "openType": int(open_type),
        "stopLossPrice": float(sl) if sl else None,
        "takeProfitPrice": float(tp) if tp else None,
    }
    data = _private("POST", "/api/v1/private/order/create", body=body)
    return {"order": data, "vol": vol, "price": px}


def close_position(position_id, vol=None):
    p = next((x for x in _private("GET", "/api/v1/private/position/open_positions") or []
              if str(x["positionId"]) == str(position_id)), None)
    if not p:
        raise MexcError("Position not found (already closed?)")
    t = ticker(p["symbol"])
    body = {"symbol": p["symbol"], "price": float(t.get("lastPrice") or p["holdAvgPrice"]),
            "vol": float(vol) if vol else float(p["holdVol"]),
            "side": 4 if p["positionType"] == 1 else 2, "type": 5,
            "openType": p["openType"], "positionId": int(p["positionId"])}
    return _private("POST", "/api/v1/private/order/create", body=body)


def set_tpsl(position_id, sl=None, tp=None):
    """Replace TP/SL on a whole position (cancels existing ones on it first)."""
    p = next((x for x in _private("GET", "/api/v1/private/position/open_positions") or []
              if str(x["positionId"]) == str(position_id)), None)
    if not p:
        raise MexcError("Position not found")
    if not sl and not tp:
        raise MexcError("Give a stop-loss and/or take-profit price")
    old = [o for o in open_tpsl() if str(o.get("positionId")) == str(position_id)]
    if old:
        _private("POST", "/api/v1/private/stoporder/cancel",
                 body=[{"symbol": o["symbol"], "stopPlanOrderId": o["id"]} for o in old])
    body = {"positionId": int(position_id), "vol": float(p["holdVol"]), "volType": 2,
            "lossTrend": 1, "profitTrend": 1,
            "stopLossPrice": float(sl) if sl else None,
            "takeProfitPrice": float(tp) if tp else None,
            "stopLossType": 0, "takeProfitType": 0}
    return _private("POST", "/api/v1/private/stoporder/place", body=body)


def cancel_tpsl(symbol, tpsl_id):
    return _private("POST", "/api/v1/private/stoporder/cancel",
                    body=[{"symbol": norm(symbol), "stopPlanOrderId": int(tpsl_id)}])


def cancel_order(order_id):
    return _private("POST", "/api/v1/private/order/cancel", body=[int(order_id)])


def cancel_all(symbol=""):
    return _private("POST", "/api/v1/private/order/cancel_all", body={"symbol": norm(symbol)})


def change_leverage(position_id, leverage):
    return _private("POST", "/api/v1/private/position/change_leverage",
                    body={"positionId": int(position_id), "leverage": int(leverage)})


def summary():
    """Light call for the dashboard header: USDT equity, unrealised PnL and open positions."""
    a = next((x for x in (_private("GET", "/api/v1/private/account/assets") or [])
              if x.get("currency") == "USDT"), {})
    pos = positions()
    upnl = a.get("unrealized")
    if upnl is None:
        upnl = sum(p.get("upnl") or 0 for p in pos)
    return {"equity": float(a.get("equity") or 0), "available": float(a.get("availableBalance") or 0),
            "position_margin": float(a.get("positionMargin") or 0), "upnl": float(upnl or 0),
            "positions": [{"positionId": p.get("positionId"), "symbol": p.get("symbol"),
                           "side": p.get("side"), "leverage": p.get("leverage"),
                           "vol": p.get("holdVol"), "entry": p.get("holdAvgPrice"),
                           "mark": p.get("mark"), "upnl": p.get("upnl"), "roe": p.get("roe")}
                          for p in pos if not p.get("error")]}
