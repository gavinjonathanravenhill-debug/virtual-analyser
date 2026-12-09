"""
alerts_routes.py - Flask blueprint for phone alerts.

Register in app.py:
    from alerts_routes import alerts_bp
    app.register_blueprint(alerts_bp)

Endpoints:
  GET  /alerts                      - test page with a "Ring my phone" button
  POST /api/alerts/test             - fires a test emergency alert
  POST /api/alerts/webhook?key=...  - webhook for Cryptocurrency Alerting
                                      (or anything else) -> rings phone
  GET  /api/alerts/receipt/<id>     - has the alert been acknowledged?

Extra env var:
  ALERT_WEBHOOK_SECRET - any random string; put it in the webhook URL as ?key=
"""
import os
import json

from flask import Blueprint, jsonify, request, render_template_string

from alerts import ring_me, receipt_status

alerts_bp = Blueprint("alerts", __name__)


@alerts_bp.route("/api/alerts/test", methods=["POST"])
def test_alert():
    res = ring_me("Test alert from Virtual Analyser - tap to acknowledge",
                  title="TEST", key="test", cooldown=10)
    return jsonify(res), (200 if res.get("ok") else 400)


@alerts_bp.route("/api/alerts/webhook", methods=["POST"])
def webhook():
    secret = os.environ.get("ALERT_WEBHOOK_SECRET")
    if not secret or request.args.get("key") != secret:
        return jsonify({"ok": False, "error": "unauthorised"}), 401

    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    msg = (payload.get("message") or payload.get("text") or payload.get("body")
           or json.dumps(payload)[:500] or "Webhook alert")
    title = payload.get("title") or payload.get("type") or "Crypto Alert"
    res = ring_me(str(msg), title=str(title), key="webhook:" + str(msg)[:80])
    return jsonify(res), (200 if res.get("ok") or res.get("skipped") else 502)


@alerts_bp.route("/api/alerts/receipt/<receipt>")
def receipt(receipt):
    return jsonify(receipt_status(receipt))


PAGE = """
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Phone Alerts</title>
<style>
 body{background:#12151c;color:#e6e6e6;font-family:-apple-system,system-ui,sans-serif;
      display:flex;flex-direction:column;align-items:center;padding:40px 20px}
 button{background:#e5484d;color:#fff;border:0;border-radius:12px;font-size:20px;
        padding:18px 32px;cursor:pointer}
 #out{margin-top:20px;font-family:monospace;font-size:13px;white-space:pre-wrap;max-width:600px}
</style></head><body>
<h2>Phone Alerts (Pushover)</h2>
<button onclick="ring()">Ring my phone</button>
<div id="out"></div>
<script>
async function ring(){
  const out=document.getElementById('out'); out.textContent='Sending...';
  const r=await fetch('/api/alerts/test',{method:'POST'}); const j=await r.json();
  out.textContent=JSON.stringify(j,null,2);
  if(j.receipt){ const t=setInterval(async()=>{
    const s=await (await fetch('/api/alerts/receipt/'+j.receipt)).json();
    if(s.acknowledged){ out.textContent+='\\nAcknowledged'; clearInterval(t);} },5000);}
}
</script></body></html>
"""


@alerts_bp.route("/alerts")
def alerts_page():
    return render_template_string(PAGE)


# ---- Floating "Ring my phone" button injected into every page ----
ALERT_BUTTON = """
<div id="ring-btn-wrap" style="position:fixed;left:16px;bottom:16px;z-index:99999;font-family:-apple-system,system-ui,sans-serif">
  <button id="ring-btn" title="Send a test alarm to your phone via Pushover"
    style="background:#e5484d;color:#fff;border:0;border-radius:999px;padding:10px 16px;font-size:14px;font-weight:600;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.4)">
    &#128276; Ring my phone</button>
  <div id="ring-msg" style="margin-top:6px;font-size:12px;color:#e6e6e6;background:rgba(0,0,0,.7);padding:4px 8px;border-radius:6px;display:none"></div>
</div>
<script>
(function(){
  var b=document.getElementById('ring-btn'), m=document.getElementById('ring-msg');
  function say(t){ m.textContent=t; m.style.display='block'; }
  b.addEventListener('click', async function(){
    b.disabled=true; say('Ringing...');
    try{
      var r=await fetch('/api/alerts/test',{method:'POST',credentials:'same-origin'});
      var j=await r.json();
      if(!j.ok){ say(j.skipped?'Wait a few seconds and try again':'Failed: '+JSON.stringify(j.error)); b.disabled=false; return; }
      say('Ringing - acknowledge on your phone');
      var t=setInterval(async function(){
        try{ var s=await (await fetch('/api/alerts/receipt/'+j.receipt,{credentials:'same-origin'})).json();
          if(s.acknowledged){ say('Acknowledged'); clearInterval(t); b.disabled=false; setTimeout(function(){m.style.display='none'},4000);} }catch(e){}
      },4000);
      setTimeout(function(){ b.disabled=false; },15000);
    }catch(e){ say('Error: '+e); b.disabled=false; }
  });
})();
</script>
"""


def init_alert_button(app):
    @app.after_request
    def _inject_alert_button(resp):
        try:
            if (resp.status_code == 200 and resp.mimetype == "text/html"
                    and not resp.direct_passthrough and not resp.is_streamed):
                html = resp.get_data(as_text=True)
                if "</body>" in html and 'id="ring-btn"' not in html:
                    i = html.rfind("</body>")
                    resp.set_data(html[:i] + ALERT_BUTTON + html[i:])
        except Exception as e:
            print(f"alert button inject skipped: {e}")
        return resp
