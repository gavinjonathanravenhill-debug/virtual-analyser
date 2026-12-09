"""BTC leverage monitor for the dashboard.

Every 60s it samples BTC perpetual open interest and funding from each venue
that answers (Binance USDT-M + COIN-M, Bybit linear + inverse, OKX USDT + USD
swaps, Hyperliquid, MEXC, Deribit), converts everything to BTC, and keeps a
rolling history. Open interest measured in BTC is the real leverage signal:
dollar OI falls whenever price falls, coin OI only falls when positions close.

Liquidations stream from Binance (forceOrder ws), Bybit (allLiquidation ws)
and OKX (REST poll). Totals are counted from when the server started.

Any venue that is geo-blocked or down is skipped and shown as such; the panel
works with whatever subset responds.
"""
import json
import os
import statistics
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import jsonify

UA = {"User-Agent": "Mozilla/5.0 (virtual-analyser)"}
SAMPLE_SECS = 60
KEEP_SECS = 72 * 3600
HIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "btc_leverage_history.json")
BIG_LIQ_USD = 50_000

_s = requests.Session()
_s.headers.update(UA)
_lock = threading.Lock()
_hist = deque()           # {"t": ms, "p": price, "oi": btc, "oiu": usd, "f": funding8h, "bf": backfilled}
_latest = {}              # last full sample
_venue_err = {}           # venue -> last error text
_liqs = deque()           # {"t": ms, "v": venue, "side": "long"/"short", "usd": float, "px": float}
_liq_src = {}             # venue -> "live" / error text
_started_ms = int(time.time() * 1000)
_mexc_ct = {"size": 0.0001}


def _get(url, **kw):
    r = _s.get(url, timeout=8, **kw)
    r.raise_for_status()
    return r.json()


# ------------------------------------------------------------------ venues
# Each returns {"oi_btc", "funding_8h", "mark", "next_funding"(ms|None), "fund_hrs"}

def v_binance():
    oi = float(_get("https://fapi.binance.com/fapi/v1/openInterest", params={"symbol": "BTCUSDT"})["openInterest"])
    pi = _get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": "BTCUSDT"})
    return {"oi_btc": oi, "funding_8h": float(pi["lastFundingRate"]), "mark": float(pi["markPrice"]),
            "next_funding": int(pi.get("nextFundingTime") or 0) or None, "fund_hrs": 8}


def v_binance_coin():
    pi = _get("https://dapi.binance.com/dapi/v1/premiumIndex", params={"symbol": "BTCUSD_PERP"})
    pi = pi[0] if isinstance(pi, list) else pi
    mark = float(pi["markPrice"])
    oi = _get("https://dapi.binance.com/dapi/v1/openInterest", params={"symbol": "BTCUSD_PERP"})
    return {"oi_btc": float(oi["openInterest"]) * 100 / mark, "funding_8h": float(pi["lastFundingRate"]),
            "mark": mark, "next_funding": int(pi.get("nextFundingTime") or 0) or None, "fund_hrs": 8}


def _bybit(cat, sym):
    t = _get("https://api.bybit.com/v5/market/tickers", params={"category": cat, "symbol": sym})["result"]["list"][0]
    hrs = float(t.get("fundingIntervalHour") or 8)
    return t, hrs


def v_bybit():
    t, hrs = _bybit("linear", "BTCUSDT")
    return {"oi_btc": float(t["openInterest"]), "funding_8h": float(t["fundingRate"]) * 8 / hrs,
            "mark": float(t["markPrice"]), "next_funding": int(t.get("nextFundingTime") or 0) or None, "fund_hrs": hrs}


def v_bybit_inv():
    t, hrs = _bybit("inverse", "BTCUSD")
    mark = float(t["markPrice"])
    return {"oi_btc": float(t["openInterest"]) / mark, "funding_8h": float(t["fundingRate"]) * 8 / hrs,
            "mark": mark, "next_funding": int(t.get("nextFundingTime") or 0) or None, "fund_hrs": hrs}


def _okx(inst):
    oi = _get("https://www.okx.com/api/v5/public/open-interest", params={"instType": "SWAP", "instId": inst})["data"][0]
    fr = _get("https://www.okx.com/api/v5/public/funding-rate", params={"instId": inst})["data"][0]
    mk = _get("https://www.okx.com/api/v5/public/mark-price", params={"instType": "SWAP", "instId": inst})["data"][0]
    ft, nft = int(fr.get("fundingTime") or 0), int(fr.get("nextFundingTime") or 0)
    hrs = round((nft - ft) / 3_600_000) if ft and nft and nft > ft else 8
    hrs = hrs or 8
    return {"oi_btc": float(oi["oiCcy"]), "funding_8h": float(fr["fundingRate"]) * 8 / hrs,
            "mark": float(mk["markPx"]), "next_funding": ft or None, "fund_hrs": hrs}


def v_okx():
    return _okx("BTC-USDT-SWAP")


def v_okx_inv():
    return _okx("BTC-USD-SWAP")


def v_hyperliquid():
    r = _s.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, timeout=8)
    r.raise_for_status()
    meta, ctxs = r.json()
    i = next(n for n, a in enumerate(meta["universe"]) if a["name"] == "BTC")
    c = ctxs[i]
    now = int(time.time() * 1000)
    return {"oi_btc": float(c["openInterest"]), "funding_8h": float(c["funding"]) * 8,
            "mark": float(c["markPx"]), "next_funding": (now // 3_600_000 + 1) * 3_600_000, "fund_hrs": 1}


def v_mexc():
    t = _get("https://contract.mexc.com/api/v1/contract/ticker", params={"symbol": "BTC_USDT"})["data"]
    hrs, nxt = 8, None
    try:
        fr = _get("https://contract.mexc.com/api/v1/contract/funding_rate/BTC_USDT")["data"]
        hrs = float(fr.get("collectCycle") or 8)
        nxt = int(fr.get("nextSettleTime") or 0) or None
    except Exception:
        pass
    return {"oi_btc": float(t["holdVol"]) * _mexc_ct["size"], "funding_8h": float(t["fundingRate"]) * 8 / hrs,
            "mark": float(t.get("fairPrice") or t["lastPrice"]), "next_funding": nxt, "fund_hrs": hrs}


def v_deribit():
    t = _get("https://www.deribit.com/api/v2/public/ticker", params={"instrument_name": "BTC-PERPETUAL"})["result"]
    mark = float(t["mark_price"])
    return {"oi_btc": float(t["open_interest"]) / mark, "funding_8h": float(t.get("funding_8h") or 0),
            "mark": mark, "next_funding": None, "fund_hrs": 8}


VENUES = {
    "Binance": v_binance, "Binance COIN-M": v_binance_coin,
    "Bybit": v_bybit, "Bybit inverse": v_bybit_inv,
    "OKX": v_okx, "OKX inverse": v_okx_inv,
    "Hyperliquid": v_hyperliquid, "MEXC": v_mexc, "Deribit": v_deribit,
}


def _call(name):
    try:
        d = VENUES[name]()
        if d["oi_btc"] <= 0 or d["mark"] <= 0:
            raise ValueError("empty data")
        _venue_err.pop(name, None)
        return name, d
    except Exception as e:
        msg = str(e)[:140]
        if _venue_err.get(name) != msg:
            print(f"btc_leverage: {name} unavailable: {msg}")
        _venue_err[name] = msg
        return name, None


def _sample():
    with ThreadPoolExecutor(max_workers=len(VENUES)) as ex:
        res = dict(ex.map(_call, VENUES))
    ok = {k: v for k, v in res.items() if v}
    if not ok:
        return None
    price = statistics.median(v["mark"] for v in ok.values())
    oi = sum(v["oi_btc"] for v in ok.values())
    fund = sum(v["funding_8h"] * v["oi_btc"] for v in ok.values()) / oi
    now = int(time.time() * 1000)
    venues = []
    for k in VENUES:
        v = res.get(k)
        venues.append({"name": k, "ok": bool(v), "err": None if v else _venue_err.get(k),
                       "oi_btc": round(v["oi_btc"], 1) if v else None,
                       "oi_usd": round(v["oi_btc"] * price) if v else None,
                       "share": round(v["oi_btc"] / oi * 100, 1) if v else None,
                       "funding_8h": v["funding_8h"] if v else None,
                       "fund_hrs": v["fund_hrs"] if v else None,
                       "next_funding": v["next_funding"] if v else None})
    venues.sort(key=lambda x: -(x["oi_btc"] or -1))
    return {"t": now, "price": price, "oi_btc": oi, "oi_usd": oi * price, "funding_8h": fund,
            "venues": venues, "live": sorted(ok)}


# ------------------------------------------------------------------ history
def _backfill(live_now):
    """Seed ~48h of 15-min history from venues that publish OI history.
    Venues without history are held flat at their current OI."""
    hist = {}
    try:
        if "Binance" in live_now["live"]:
            rows = _get("https://fapi.binance.com/futures/data/openInterestHist",
                        params={"symbol": "BTCUSDT", "period": "15m", "limit": 200})
            hist["Binance"] = {int(r["timestamp"]) // 900_000: float(r["sumOpenInterest"]) for r in rows}
    except Exception as e:
        print(f"btc_leverage: binance OI history failed: {e}")
    try:
        if "Bybit" in live_now["live"]:
            rows = _get("https://api.bybit.com/v5/market/open-interest",
                        params={"category": "linear", "symbol": "BTCUSDT", "intervalTime": "15min", "limit": 200})["result"]["list"]
            hist["Bybit"] = {int(r["timestamp"]) // 900_000: float(r["openInterest"]) for r in rows}
    except Exception as e:
        print(f"btc_leverage: bybit OI history failed: {e}")
    if not hist:
        return []
    try:
        kl = _get("https://api.mexc.com/api/v3/klines", params={"symbol": "BTCUSDT", "interval": "15m", "limit": 200})
        px = {int(k[0]) // 900_000: float(k[4]) for k in kl}
    except Exception as e:
        print(f"btc_leverage: price history failed: {e}")
        return []
    cur = {v["name"]: v["oi_btc"] for v in live_now["venues"] if v["ok"]}
    flat = sum(o for n, o in cur.items() if n not in hist)
    buckets = sorted(set.intersection(*(set(h) for h in hist.values())) & set(px))
    out = []
    for b in buckets:
        oi = flat + sum(h[b] for h in hist.values())
        out.append({"t": (b + 1) * 900_000, "p": px[b], "oi": oi, "oiu": oi * px[b], "f": None, "bf": True})
    print(f"btc_leverage: backfilled {len(out)} x 15m points from {', '.join(hist)}")
    return [x for x in out if x["t"] < live_now["t"] - 60_000]


def _load():
    try:
        with open(HIST_FILE) as f:
            rows = json.load(f)
        cut = time.time() * 1000 - KEEP_SECS * 1000
        return [r for r in rows if r["t"] > cut]
    except Exception:
        return []


def _save():
    try:
        with _lock:
            rows = list(_hist)
        with open(HIST_FILE + ".tmp", "w") as f:
            json.dump(rows, f)
        os.replace(HIST_FILE + ".tmp", HIST_FILE)
    except Exception as e:
        print(f"btc_leverage: save failed: {e}")


def _sampler():
    try:
        d = _get("https://contract.mexc.com/api/v1/contract/detail", params={"symbol": "BTC_USDT"})["data"]
        _mexc_ct["size"] = float(d.get("contractSize") or 0.0001)
    except Exception:
        pass
    first, n = True, 0
    for r in _load():
        _hist.append(r)
    while True:
        try:
            s = _sample()
            if s:
                with _lock:
                    _latest.clear()
                    _latest.update(s)
                if first:
                    print(f"btc_leverage: live venues = {', '.join(s['live'])}; "
                          f"down = {', '.join(sorted(_venue_err)) or 'none'}")
                    live_pts = [x for x in _hist if not x.get("bf")]
                    if not live_pts or live_pts[0]["t"] > s["t"] - 20 * 3600_000:
                        bf = _backfill(s)
                        oldest_live = live_pts[0]["t"] if live_pts else s["t"]
                        with _lock:
                            keep = [x for x in _hist if not x.get("bf")]
                            _hist.clear()
                            _hist.extend([x for x in bf if x["t"] < oldest_live] + keep)
                    first = False
                with _lock:
                    _hist.append({"t": s["t"], "p": s["price"], "oi": s["oi_btc"], "oiu": s["oi_usd"],
                                  "f": s["funding_8h"], "bf": False})
                    cut = s["t"] - KEEP_SECS * 1000
                    while _hist and _hist[0]["t"] < cut:
                        _hist.popleft()
                n += 1
                if n % 10 == 0:
                    _save()
        except Exception as e:
            print(f"btc_leverage: sample failed: {e}")
        time.sleep(SAMPLE_SECS)


# ------------------------------------------------------------------ liquidations
def _add_liq(venue, side, usd, px, t):
    with _lock:
        _liqs.append({"t": int(t), "v": venue, "side": side, "usd": usd, "px": px})
        cut = time.time() * 1000 - 25 * 3600_000
        while _liqs and _liqs[0]["t"] < cut:
            _liqs.popleft()


def _ws_loop(name, url, on_open, on_msg, ping=None):
    try:
        from websockets.sync.client import connect
    except Exception as e:
        _liq_src[name] = f"websockets lib missing: {e}"
        return
    backoff = 5
    while True:
        try:
            with connect(url, open_timeout=15, close_timeout=5, max_size=2 ** 20) as ws:
                if on_open:
                    ws.send(json.dumps(on_open))
                _liq_src[name] = "live"
                print(f"btc_leverage: {name} liquidation stream connected")
                backoff = 5
                while True:
                    try:
                        msg = ws.recv(timeout=20)
                    except TimeoutError:
                        if ping:
                            ws.send(json.dumps(ping))
                        continue
                    try:
                        on_msg(json.loads(msg))
                    except Exception:
                        pass
        except Exception as e:
            msg = str(e)[:140]
            if _liq_src.get(name) != msg:
                print(f"btc_leverage: {name} liquidation stream down: {msg}")
            _liq_src[name] = msg
        time.sleep(backoff)
        backoff = min(backoff * 2, 300)


def _binance_msg(m):
    o = m.get("o") or {}
    if o.get("s") != "BTCUSDT":
        return
    qty = float(o.get("z") or o.get("q") or 0)
    px = float(o.get("ap") or o.get("p") or 0)
    # a forced SELL closes a long
    _add_liq("Binance", "long" if o.get("S") == "SELL" else "short", qty * px, px, o.get("T") or m.get("E"))


def _bybit_msg(m):
    if not str(m.get("topic", "")).startswith("allLiquidation"):
        return
    for x in m.get("data") or []:
        qty, px = float(x.get("v") or 0), float(x.get("p") or 0)
        # Bybit: S == "Buy" means a long position was liquidated
        _add_liq("Bybit", "long" if x.get("S") == "Buy" else "short", qty * px, px, x.get("T") or m.get("ts"))


def _okx_poll():
    seen = deque(maxlen=2000)
    seen_set = set()
    while True:
        try:
            d = _get("https://www.okx.com/api/v5/public/liquidation-orders",
                     params={"instType": "SWAP", "uly": "BTC-USDT", "state": "filled", "limit": 100})
            for grp in d.get("data") or []:
                for x in grp.get("details") or []:
                    key = (x.get("ts"), x.get("sz"), x.get("bkPx"), x.get("side"))
                    if key in seen_set:
                        continue
                    if len(seen) == seen.maxlen:
                        seen_set.discard(seen[0])
                    seen.append(key)
                    seen_set.add(key)
                    t = int(x.get("ts") or 0)
                    if t < _started_ms:
                        continue
                    px = float(x.get("bkPx") or 0)
                    usd = float(x.get("sz") or 0) * 0.01 * px   # BTC-USDT-SWAP: 0.01 BTC per contract
                    ps = x.get("posSide")
                    side = ps if ps in ("long", "short") else ("long" if x.get("side") == "sell" else "short")
                    _add_liq("OKX", side, usd, px, t)
            if _liq_src.get("OKX") != "live":
                print("btc_leverage: OKX liquidation poll live")
            _liq_src["OKX"] = "live"
        except Exception as e:
            msg = str(e)[:140]
            if _liq_src.get("OKX") != msg:
                print(f"btc_leverage: OKX liquidation poll down: {msg}")
            _liq_src["OKX"] = msg
        time.sleep(20)


def _liq_window(secs):
    cut = time.time() * 1000 - secs * 1000
    lo = sh = 0.0
    with _lock:
        for x in _liqs:
            if x["t"] >= cut:
                if x["side"] == "long":
                    lo += x["usd"]
                else:
                    sh += x["usd"]
    return {"long": round(lo), "short": round(sh), "total": round(lo + sh),
            "complete": (time.time() * 1000 - _started_ms) >= secs * 1000}


# ------------------------------------------------------------------ analysis
def _at(hist, t):
    """Last point at or before t."""
    best = None
    for x in hist:
        if x["t"] <= t:
            best = x
        else:
            break
    return best


def _regime(dp, doi):
    if doi is None or dp is None:
        return None
    if abs(doi) < 0.5:
        return "Flat OI"
    if doi > 0:
        return "Long build-up" if dp >= 0 else "Short build-up"
    return "Short covering" if dp >= 0 else "Long unwind"


def _read(regime, f8):
    if f8 is None or regime is None:
        return "Collecting data…"
    hot, neg = f8 > 0.0002, f8 < 0
    paying = "shorts are paying longs" if neg else "longs are paying shorts"
    if regime == "Short build-up":
        return ("Shorts piling in and paying funding — crowded short, squeeze fuel building." if neg else
                f"Shorts piling in while {paying} — two-way risk: a reclaim squeezes new shorts, a break liquidates late longs.")
    if regime == "Long build-up":
        return ("Longs piling in and paying up — crowded long, flush risk on any dip." if hot else
                f"New longs opening with {paying} at a calm rate — trend has leverage behind it, not yet overheated.")
    if regime == "Long unwind":
        return "Longs closing or being liquidated — leverage clearing out; watch for funding to reset and OI to base."
    if regime == "Short covering":
        return "Price rising on shorts closing, not fresh longs — rally is fragile unless OI starts rebuilding."
    return f"Open interest roughly flat; {paying}."


def snapshot():
    with _lock:
        s = dict(_latest)
        hist = list(_hist)
    if not s:
        return {"ok": False, "error": "warming up — first sample not in yet",
                "venues_down": dict(_venue_err)}
    now = s["t"]
    deltas = {}
    for lab, secs in (("1h", 3600), ("4h", 4 * 3600), ("24h", 24 * 3600)):
        p0 = _at(hist, now - secs * 1000)
        if p0 and now - p0["t"] < secs * 1000 + 30 * 60_000:
            dp = (s["price"] / p0["p"] - 1) * 100
            doi = (s["oi_btc"] / p0["oi"] - 1) * 100
            doiu = (s["oi_usd"] / p0["oiu"] - 1) * 100 if p0.get("oiu") else None
            deltas[lab] = {"price_pct": round(dp, 2), "oi_btc_pct": round(doi, 2), "oi_usd_pct": round(doiu, 2) if doiu is not None else None,
                           "oi_btc_chg": round(s["oi_btc"] - p0["oi"]), "regime": _regime(dp, doi),
                           "backfilled": bool(p0.get("bf"))}
        else:
            deltas[lab] = None
    main = deltas.get("4h") or deltas.get("1h")
    # chart: last 24h, one point per 5 min
    cut = now - 24 * 3600_000
    pts, last_b = [], None
    for x in hist:
        if x["t"] < cut:
            continue
        b = x["t"] // 300_000
        if b != last_b:
            pts.append({"t": x["t"], "p": round(x["p"], 1), "oi": round(x["oi"]), "f": x["f"], "bf": x.get("bf", False)})
            last_b = b
        else:
            pts[-1] = {"t": x["t"], "p": round(x["p"], 1), "oi": round(x["oi"]), "f": x["f"], "bf": x.get("bf", False)}
    with _lock:
        recent = [x for x in reversed(_liqs) if x["usd"] >= BIG_LIQ_USD][:20]
    return {
        "ok": True, "updated": now, "price": round(s["price"], 1),
        "oi_btc": round(s["oi_btc"]), "oi_usd": round(s["oi_usd"]),
        "funding_8h": s["funding_8h"], "funding_ann": s["funding_8h"] * 3 * 365,
        "venues": s["venues"], "deltas": deltas,
        "regime": main["regime"] if main else None,
        "read": _read(main["regime"] if main else None, s["funding_8h"]),
        "liq": {"1h": _liq_window(3600), "4h": _liq_window(4 * 3600), "24h": _liq_window(24 * 3600),
                "sources": dict(_liq_src), "since": _started_ms},
        "recent_liqs": recent, "history": pts,
    }


# ------------------------------------------------------------------ wiring
_started = False


def init_btc_leverage(app, auth):
    global _started

    @app.route("/api/btc-leverage")
    @auth
    def btc_leverage_api():
        try:
            return jsonify(snapshot())
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    if _started:
        return
    _started = True
    threading.Thread(target=_sampler, name="btc-lev-sampler", daemon=True).start()
    threading.Thread(target=_ws_loop, name="btc-lev-binance", daemon=True,
                     args=("Binance", "wss://fstream.binance.com/ws/btcusdt@forceOrder", None, _binance_msg)).start()
    threading.Thread(target=_ws_loop, name="btc-lev-bybit", daemon=True,
                     args=("Bybit", "wss://stream.bybit.com/v5/public/linear",
                           {"op": "subscribe", "args": ["allLiquidation.BTCUSDT"]}, _bybit_msg, {"op": "ping"})).start()
    threading.Thread(target=_okx_poll, name="btc-lev-okx", daemon=True).start()
