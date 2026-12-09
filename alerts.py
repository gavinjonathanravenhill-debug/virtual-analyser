"""
alerts.py - ring G dog's phone via Pushover emergency priority.

Env vars (set on Railway):
  PUSHOVER_APP_TOKEN   - API token from your Pushover application
  PUSHOVER_USER_KEY    - your Pushover user key
  ALERT_COOLDOWN_SECS  - optional, default 300 (per alert key)

Usage:
  from alerts import ring_me, notify
  ring_me("BTC broke 100k", key="btc-100k")   # loud, repeats until acknowledged
  notify("Pump detector: XYZ score 82")       # normal push, no repeat
"""
import os
import time
import threading
import logging

import requests

log = logging.getLogger(__name__)

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
RECEIPT_URL = "https://api.pushover.net/1/receipts/{receipt}.json?token={token}"

_last_sent = {}
_lock = threading.Lock()
_receipts = []          # receipts of emergency alerts sent since start (for stop_ringing)
_events = []            # recent alerts, shown as a flash on every open page
_event_id = 0


def _record_event(title, message):
    global _event_id
    with _lock:
        _event_id += 1
        _events.append({"id": _event_id, "ts": time.time(), "title": title, "message": message})
        del _events[:-50]


def recent_events(since=0):
    with _lock:
        return {"last": _event_id, "events": [e for e in _events if e["id"] > since]}


def _cooldown_ok(key, cooldown):
    now = time.time()
    with _lock:
        last = _last_sent.get(key, 0)
        if now - last < cooldown:
            return False
        _last_sent[key] = now
        return True


def _send(message, title, priority, sound, url=None, url_title=None,
          retry=60, expire=1800):
    token = os.environ.get("PUSHOVER_APP_TOKEN")
    user = os.environ.get("PUSHOVER_USER_KEY")
    if not token or not user:
        return {"ok": False, "error": "PUSHOVER_APP_TOKEN / PUSHOVER_USER_KEY not set"}

    data = {
        "token": token,
        "user": user,
        "message": message[:1024],
        "title": (title or "Virtual Analyser")[:250],
        "priority": priority,
        "sound": sound,
    }
    if priority == 2:
        data["retry"] = max(30, int(retry))       # Pushover minimum 30s
        data["expire"] = min(10800, int(expire))  # Pushover maximum 3h
        data["tags"] = "va"                       # lets stop_ringing() cancel them all
    if url:
        data["url"] = url
        data["url_title"] = url_title or "Open"

    try:
        r = requests.post(PUSHOVER_URL, data=data, timeout=10)
        body = r.json()
        if r.status_code == 200 and body.get("status") == 1:
            if body.get("receipt"):
                with _lock:
                    _receipts.append(body["receipt"])
                    del _receipts[:-50]
            return {"ok": True, "receipt": body.get("receipt")}
        return {"ok": False, "error": body.get("errors") or r.text}
    except Exception as e:
        log.exception("Pushover send failed")
        return {"ok": False, "error": str(e)}


def ring_me(message, title="ALERT", key=None, cooldown=None, url=None,
            retry=60, expire=1800, sound="persistent"):
    """Emergency alert: sounds every `retry` seconds until acknowledged
    (or `expire` seconds pass). `key` groups repeats for the cooldown."""
    key = key or message
    cooldown = cooldown if cooldown is not None else int(os.environ.get("ALERT_COOLDOWN_SECS", 300))
    if not _cooldown_ok(key, cooldown):
        return {"ok": False, "skipped": "cooldown", "key": key}
    _record_event(title, message)
    return _send(message, title, priority=2, sound=sound, url=url,
                 retry=retry, expire=expire)


def notify(message, title="Virtual Analyser", key=None, cooldown=60, url=None):
    """Normal (non-repeating) push notification."""
    key = "notify:" + (key or message)
    if not _cooldown_ok(key, cooldown):
        return {"ok": False, "skipped": "cooldown", "key": key}
    return _send(message, title, priority=1, sound="pushover", url=url)


def receipt_status(receipt):
    """Check whether an emergency alert has been acknowledged."""
    token = os.environ.get("PUSHOVER_APP_TOKEN")
    try:
        r = requests.get(RECEIPT_URL.format(receipt=receipt, token=token), timeout=10)
        return r.json()
    except Exception as e:
        return {"status": 0, "error": str(e)}


def stop_ringing():
    """Cancel every emergency alert from this site that is still repeating."""
    token = os.environ.get("PUSHOVER_APP_TOKEN")
    cancelled, errors = 0, []
    try:
        r = requests.post("https://api.pushover.net/1/receipts/cancel_by_tag/va.json",
                          data={"token": token}, timeout=10)
        cancelled += int(r.json().get("canceled", 0) or 0)
    except Exception as e:
        errors.append(str(e))
    with _lock:
        pending = list(_receipts)
    for rc in pending:
        try:
            requests.post(f"https://api.pushover.net/1/receipts/{rc}/cancel.json",
                          data={"token": token}, timeout=10)
        except Exception as e:
            errors.append(str(e))
    with _lock:
        _receipts.clear()
    return {"ok": not errors or cancelled > 0 or bool(pending), "cancelled": cancelled,
            "receipts": len(pending), "errors": errors[:3]}
