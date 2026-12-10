"""
price_alerts.py - user-defined alerts for BTC / ETH / SOL that ring the phone (Pushover).

Alert kinds:
  price_above    price >= value
  price_below    price <= value
  range          value <= price <= value2   (fires on entering the range)
  pct_up         price up   >= value % over `window` minutes
  pct_down       price down >= value % over `window` minutes
  pct_any        price move >= value % either way over `window` minutes
  funding_above  perp funding rate (%) >= value     e.g. 0.01
  funding_below  perp funding rate (%) <= value     e.g. 0  (= negative funding)

Each alert fires when its condition becomes true. "Once" alerts then switch
themselves off; "repeat" alerts re-arm when the condition goes false again.

Data: MEXC perpetuals (price, funding, 24h change), Coinbase spot as price fallback.
Storage: SQLite next to SIGNAL_DB (Railway volume) or the app folder.
"""
import os
import time
import sqlite3
import threading
from collections import deque

import requests

COINS = ["BTC", "ETH", "SOL"]
KINDS = ["price_above", "price_below", "range", "pct_up", "pct_down", "pct_any",
         "funding_above", "funding_below"]
CHECK_SECS = 20

_base = os.path.dirname(os.getenv("SIGNAL_DB", "")) or os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("PRICE_ALERTS_DB", os.path.join(_base, "price_alerts.db"))

_lock = threading.Lock()
_history = {c: deque(maxlen=2000) for c in COINS}   # (ts, price), ~11h at 20s
_market = {}                                         # coin -> latest snapshot
_started = False


# ------------------------------------------------------------------ storage ---
def db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coin TEXT, kind TEXT, value REAL, value2 REAL, window INTEGER,
            repeat INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1, armed INTEGER DEFAULT 1,
            note TEXT, created INTEGER, last_fired INTEGER, fired_count INTEGER DEFAULT 0)""")


def list_rules():
    with _lock, db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM rules ORDER BY id DESC")]


def _validate(coin, kind, value, value2, window):
    coin = str(coin).upper()
    if coin not in COINS:
        raise ValueError("coin must be one of " + ", ".join(COINS))
    if kind not in KINDS:
        raise ValueError("unknown alert type")
    value = float(value)
    value2 = float(value2) if value2 not in (None, "") else None
    if kind == "range":
        if value2 is None:
            raise ValueError("range needs a low and a high price")
        value, value2 = min(value, value2), max(value, value2)
    else:
        value2 = None
    if kind.startswith("pct"):
        window = int(window or 60)
        if value <= 0:
            raise ValueError("% move must be above 0")
    else:
        window = None
    return coin, kind, value, value2, window


def _start_armed(coin, kind, value, value2, window):
    """Don't fire instantly if the condition is already true: start disarmed."""
    snap = _market.get(coin)
    if snap:
        try:
            if _condition({"coin": coin, "kind": kind, "value": value, "value2": value2,
                           "window": window}, snap)[0]:
                return 0
        except Exception:
            pass
    return 1


def add_rule(coin, kind, value, value2=None, window=None, repeat=False, note=""):
    coin, kind, value, value2, window = _validate(coin, kind, value, value2, window)
    armed = _start_armed(coin, kind, value, value2, window)
    with _lock, db() as c:
        cur = c.execute("""INSERT INTO rules (coin, kind, value, value2, window, repeat, enabled,
                           armed, note, created) VALUES (?,?,?,?,?,?,1,?,?,?)""",
                        (coin, kind, value, value2, window, 1 if repeat else 0, armed,
                         (note or "")[:80], int(time.time())))
        return cur.lastrowid, bool(armed)


def update_rule(rule_id, coin, kind, value, value2=None, window=None, repeat=False, note=""):
    """Change an existing alert. It is switched on and re-armed with the new settings."""
    coin, kind, value, value2, window = _validate(coin, kind, value, value2, window)
    armed = _start_armed(coin, kind, value, value2, window)
    with _lock, db() as c:
        n = c.execute("""UPDATE rules SET coin=?, kind=?, value=?, value2=?, window=?, repeat=?,
                         note=?, enabled=1, armed=? WHERE id=?""",
                      (coin, kind, value, value2, window, 1 if repeat else 0,
                       (note or "")[:80], armed, int(rule_id))).rowcount
    if not n:
        raise ValueError("alert not found")
    return bool(armed)


def set_enabled(rule_id, enabled):
    with _lock, db() as c:
        return c.execute("UPDATE rules SET enabled=?, armed=1 WHERE id=?",
                         (1 if enabled else 0, int(rule_id))).rowcount


def delete_rule(rule_id):
    with _lock, db() as c:
        return c.execute("DELETE FROM rules WHERE id=?", (int(rule_id),)).rowcount


# ------------------------------------------------------------------ market ---
def _mexc(coin):
    r = requests.get("https://contract.mexc.com/api/v1/contract/ticker",
                     params={"symbol": f"{coin}_USDT"}, timeout=8)
    d = (r.json() or {}).get("data") or {}
    return {
        "price": float(d["lastPrice"]),
        "funding_pct": float(d.get("fundingRate") or 0) * 100,
        "chg24_pct": float(d.get("riseFallRate") or 0) * 100,
    }


def _coinbase(coin):
    r = requests.get(f"https://api.coinbase.com/v2/prices/{coin}-USD/spot", timeout=8)
    return {"price": float(r.json()["data"]["amount"]), "funding_pct": None, "chg24_pct": None}


def refresh_market():
    now = time.time()
    for coin in COINS:
        snap = None
        try:
            snap = _mexc(coin)
        except Exception:
            try:
                snap = _coinbase(coin)
            except Exception as e:
                print(f"price_alerts: no price for {coin}: {e}")
        if snap:
            snap["ts"] = now
            _history[coin].append((now, snap["price"]))
            _market[coin] = snap
    return _market


def pct_change(coin, minutes):
    """% change over the last `minutes`. 1440 uses the exchange's 24h figure."""
    snap = _market.get(coin)
    if not snap:
        return None
    if minutes >= 1440 and snap.get("chg24_pct") is not None:
        return snap["chg24_pct"]
    cutoff = time.time() - minutes * 60
    hist = _history[coin]
    if not hist or hist[0][0] > cutoff + 30:
        return None                        # not enough history yet (just restarted)
    past = None
    for ts, p in hist:
        if ts <= cutoff:
            past = p
        else:
            break
    if not past:
        past = hist[0][1]
    return (snap["price"] - past) / past * 100


def market_view():
    out = {}
    for coin in COINS:
        s = _market.get(coin) or {}
        out[coin] = {**s, "chg15_pct": pct_change(coin, 15), "chg60_pct": pct_change(coin, 60)}
    return out


# ------------------------------------------------------------------ rules ---
def _fmt_price(p):
    return f"{p:,.2f}" if p < 1000 else f"{p:,.0f}"


def _condition(rule, snap):
    """Returns (is_true, current value text)."""
    k, v, coin = rule["kind"], rule["value"], rule["coin"]
    price = snap["price"]
    if k == "price_above":
        return price >= v, f"price {_fmt_price(price)}"
    if k == "price_below":
        return price <= v, f"price {_fmt_price(price)}"
    if k == "range":
        return rule["value"] <= price <= rule["value2"], f"price {_fmt_price(price)}"
    if k.startswith("pct"):
        ch = pct_change(coin, rule["window"] or 60)
        if ch is None:
            return False, "warming up"
        hit = {"pct_up": ch >= v, "pct_down": ch <= -v, "pct_any": abs(ch) >= v}[k]
        return hit, f"{ch:+.2f}% in {rule['window']}m (price {_fmt_price(price)})"
    if k.startswith("funding"):
        f = snap.get("funding_pct")
        if f is None:
            return False, "no funding data"
        hit = f >= v if k == "funding_above" else f <= v
        return hit, f"funding {f:+.4f}%"
    return False, ""


def describe(rule):
    k, v = rule["kind"], rule["value"]
    return {
        "price_above": f"price above {_fmt_price(v)}",
        "price_below": f"price below {_fmt_price(v)}",
        "range": f"price enters {_fmt_price(v)} - {_fmt_price(rule['value2'] or 0)}",
        "pct_up": f"up {v:g}% in {rule['window']}m",
        "pct_down": f"down {v:g}% in {rule['window']}m",
        "pct_any": f"moves {v:g}% in {rule['window']}m",
        "funding_above": f"funding above {v:g}%",
        "funding_below": f"funding below {v:g}%",
    }.get(k, k)


def check_rules():
    from alerts import ring_me
    for r in list_rules():
        if not r["enabled"]:
            continue
        snap = _market.get(r["coin"])
        if not snap:
            continue
        hit, now_txt = _condition(r, snap)
        if hit and r["armed"]:
            msg = f"{r['coin']} {describe(r)} - now {now_txt}"
            if r["note"]:
                msg += f" ({r['note']})"
            res = ring_me(msg, title=f"{r['coin']} ALERT", key=f"rule:{r['id']}", cooldown=60)
            print(f"price_alerts fired #{r['id']}: {msg} -> {res}")
            with _lock, db() as c:
                if r["repeat"]:
                    c.execute("UPDATE rules SET armed=0, last_fired=?, fired_count=fired_count+1 "
                              "WHERE id=?", (int(time.time()), r["id"]))
                else:
                    c.execute("UPDATE rules SET armed=0, enabled=0, last_fired=?, "
                              "fired_count=fired_count+1 WHERE id=?", (int(time.time()), r["id"]))
        elif not hit and not r["armed"]:
            with _lock, db() as c:          # condition cleared: re-arm
                c.execute("UPDATE rules SET armed=1 WHERE id=?", (r["id"],))


def rules_view():
    out = []
    for r in list_rules():
        snap = _market.get(r["coin"])
        now_txt = _condition(r, snap)[1] if snap else ""
        out.append({**r, "desc": describe(r), "now": now_txt})
    return out


def _loop():
    while True:
        try:
            refresh_market()
            check_rules()
        except Exception as e:
            print(f"price_alerts loop error: {e}")
        time.sleep(CHECK_SECS)


def start():
    global _started
    if _started:
        return
    _started = True
    init_db()
    threading.Thread(target=_loop, name="price-alerts", daemon=True).start()
