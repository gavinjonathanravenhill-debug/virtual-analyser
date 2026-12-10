"""
alerts_routes.py - Flask blueprint for phone alerts.

Register in app.py:
    from alerts_routes import alerts_bp, init_alert_button
    app.register_blueprint(alerts_bp)
    init_alert_button(app)

Endpoints:
  GET    /alerts                         - alerts manager page (BTC/ETH/SOL rules + test button)
  POST   /api/alerts/test                - fires a test emergency alert
  GET    /api/alerts/rules               - rules + live market
  POST   /api/alerts/rules               - create a rule (JSON)
  POST   /api/alerts/rules/<id>/toggle   - switch a rule on/off
  DELETE /api/alerts/rules/<id>          - delete a rule
  POST   /api/alerts/webhook?key=...     - webhook (Cryptocurrency Alerting etc.) -> rings phone
  GET    /api/alerts/receipt/<id>        - has the alert been acknowledged?

Env: PUSHOVER_APP_TOKEN, PUSHOVER_USER_KEY, ALERT_WEBHOOK_SECRET
"""
import os
import json

from flask import Blueprint, jsonify, request, render_template_string

from alerts import ring_me, receipt_status, stop_ringing, recent_events
import price_alerts

alerts_bp = Blueprint("alerts", __name__)
price_alerts.start()


@alerts_bp.route("/api/alerts/test", methods=["POST"])
def test_alert():
    res = ring_me("Test alert from Virtual Analyser - tap to acknowledge",
                  title="TEST", key="test", cooldown=10, retry=30, expire=90)
    return jsonify(res), (200 if res.get("ok") else 400)


@alerts_bp.route("/api/alerts/events")
def alert_events():
    return jsonify(recent_events(int(request.args.get("since", 0) or 0)))


@alerts_bp.route("/api/alerts/stop", methods=["POST"])
def stop_alerts():
    return jsonify(stop_ringing())


@alerts_bp.route("/api/alerts/rules", methods=["GET"])
def get_rules():
    return jsonify({"rules": price_alerts.rules_view(), "market": price_alerts.market_view(),
                    "coins": price_alerts.COINS})


@alerts_bp.route("/api/alerts/rules", methods=["POST"])
def create_rule():
    d = request.get_json(silent=True) or {}
    try:
        rid, armed = price_alerts.add_rule(d.get("coin"), d.get("kind"), d.get("value"),
                                           d.get("value2"), d.get("window"),
                                           bool(d.get("repeat")), d.get("note", ""))
        return jsonify({"ok": True, "id": rid, "armed": armed})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@alerts_bp.route("/api/alerts/rules/<int:rid>", methods=["POST"])
def edit_rule(rid):
    d = request.get_json(silent=True) or {}
    try:
        armed = price_alerts.update_rule(rid, d.get("coin"), d.get("kind"), d.get("value"),
                                         d.get("value2"), d.get("window"),
                                         bool(d.get("repeat")), d.get("note", ""))
        return jsonify({"ok": True, "id": rid, "armed": armed})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@alerts_bp.route("/api/alerts/rules/<int:rid>/toggle", methods=["POST"])
def toggle_rule(rid):
    d = request.get_json(silent=True) or {}
    return jsonify({"ok": bool(price_alerts.set_enabled(rid, bool(d.get("enabled"))))})


@alerts_bp.route("/api/alerts/rules/<int:rid>", methods=["DELETE"])
def remove_rule(rid):
    return jsonify({"ok": bool(price_alerts.delete_rule(rid))})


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


PAGE = r"""
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Phone Alerts</title>
<style>
 *{box-sizing:border-box}
 body{background:#12151c;color:#e6e6e6;font-family:-apple-system,system-ui,sans-serif;margin:0;padding:20px;max-width:900px;margin:auto}
 h2{margin:0 0 4px} .sub{color:#8a93a6;font-size:13px;margin-bottom:18px}
 a{color:#7cc4ff}
 .tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:18px}
 .tile{background:#1b2029;border-radius:10px;padding:10px 12px}
 .tile b{font-size:13px;color:#8a93a6} .tile .p{font-size:20px;font-weight:600;margin:2px 0}
 .tile .s{font-size:12px;color:#8a93a6}
 .up{color:#30a46c} .dn{color:#e5484d}
 .card{background:#1b2029;border-radius:10px;padding:14px;margin-bottom:18px}
 .row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
 select,input{background:#12151c;color:#e6e6e6;border:1px solid #2c3340;border-radius:8px;padding:9px;font-size:15px}
 input[type=number]{width:120px} input.note{flex:1;min-width:140px}
 button{border:0;border-radius:8px;padding:10px 16px;font-size:15px;font-weight:600;cursor:pointer}
 .add{background:#30a46c;color:#fff} .ring{background:#e5484d;color:#fff}
 .del{background:#2c3340;color:#e6e6e6;padding:6px 10px;font-size:13px}
 table{width:100%;border-collapse:collapse;font-size:14px}
 th,td{text-align:left;padding:8px 6px;border-bottom:1px solid #232a35;vertical-align:middle}
 th{color:#8a93a6;font-weight:500;font-size:12px}
 .off{opacity:.45} .tag{font-size:11px;padding:2px 6px;border-radius:6px;background:#2c3340}
 .sw{position:relative;width:42px;height:24px;display:inline-block}
 .sw input{display:none} .sl{position:absolute;inset:0;background:#2c3340;border-radius:24px;cursor:pointer}
 .sl:before{content:"";position:absolute;width:18px;height:18px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s}
 .sw input:checked+.sl{background:#30a46c} .sw input:checked+.sl:before{transform:translateX(18px)}
 #msg{font-size:13px;margin-top:8px;color:#8a93a6}
 @media(max-width:600px){.tiles{grid-template-columns:1fr}.hide-m{display:none}}
</style></head><body>
<div class="row" style="justify-content:space-between">
  <div><h2>Phone Alerts</h2><div class="sub">Rings your phone (Pushover) until you acknowledge. <a href="/">&larr; Dashboard</a></div></div>
  <div class="row"><button class="del" id="stop-btn" style="padding:10px 14px;font-size:15px">Stop ringing</button>
  <button class="ring" id="ring-btn">&#128276; Test ring</button></div>
</div>

<div class="tiles" id="tiles"></div>

<div class="card">
  <div class="row">
    <select id="coin"><option>BTC</option><option>ETH</option><option>SOL</option></select>
    <select id="kind">
      <option value="price_above">Price above</option>
      <option value="price_below">Price below</option>
      <option value="range">Price enters range</option>
      <option value="pct_any">% move (either way)</option>
      <option value="pct_up">% up</option>
      <option value="pct_down">% down</option>
      <option value="funding_above">Funding above %</option>
      <option value="funding_below">Funding below %</option>
    </select>
    <input type="number" id="v1" step="any" placeholder="Price">
    <input type="number" id="v2" step="any" placeholder="High" style="display:none">
    <select id="win" style="display:none">
      <option value="5">in 5 min</option><option value="15">in 15 min</option>
      <option value="60" selected>in 1 hour</option><option value="240">in 4 hours</option>
      <option value="1440">in 24 hours</option>
    </select>
    <select id="rep"><option value="0">Once</option><option value="1">Repeat</option></select>
    <input class="note" id="note" placeholder="Note (optional)">
    <button class="add" id="add">Add alert</button>
    <button class="del" id="cancel-edit" style="display:none;padding:10px 14px;font-size:15px">Cancel</button>
  </div>
  <div id="hint" class="sub" style="margin:8px 0 0"></div>
  <div id="msg"></div>
</div>

<table><thead><tr><th>On</th><th>Coin</th><th>Alert</th><th class="hide-m">Now</th><th class="hide-m">Fired</th><th></th></tr></thead>
<tbody id="rules"><tr><td colspan="6" class="sub">Loading...</td></tr></tbody></table>

<script>
const $=id=>document.getElementById(id);
const HINT={price_above:"Rings when price goes at or above this.",price_below:"Rings when price goes at or below this.",
 range:"Rings when price moves into the range (low and high).",pct_any:"Rings on a move of this % either way within the time window.",
 pct_up:"Rings on a rise of this % within the time window.",pct_down:"Rings on a drop of this % within the time window.",
 funding_above:"Funding per 8h in %, e.g. 0.01 = normal, 0.05 = hot longs.",funding_below:"Funding per 8h in %. Use 0 to ring when funding goes negative."};
function form(){const k=$('kind').value;
 $('v2').style.display=k==='range'?'':'none';
 $('win').style.display=k.startsWith('pct')?'':'none';
 $('v1').placeholder=k==='range'?'Low':k.startsWith('pct')?'%':k.startsWith('funding')?'Funding %':'Price';
 $('hint').textContent=HINT[k]+' "Once" switches itself off after ringing; "Repeat" re-arms when the condition clears.';}
$('kind').onchange=form; form();
function fp(p){return p==null?'-':(p>=1000?p.toLocaleString(undefined,{maximumFractionDigits:0}):p.toFixed(2))}
function pc(v){return v==null?'<span class="s">-</span>':`<span class="${v>=0?'up':'dn'}">${v>=0?'+':''}${v.toFixed(2)}%</span>`}
function ago(t){if(!t)return '-';const s=Date.now()/1000-t;return s<60?'just now':s<3600?Math.floor(s/60)+'m ago':s<86400?Math.floor(s/3600)+'h ago':Math.floor(s/86400)+'d ago'}
async function load(){
 const d=await (await fetch('/api/alerts/rules',{credentials:'same-origin'})).json();
 $('tiles').innerHTML=d.coins.map(c=>{const m=d.market[c]||{};return `<div class="tile"><b>${c}</b>
   <div class="p">${fp(m.price)}</div><div class="s">15m ${pc(m.chg15_pct)} &middot; 1h ${pc(m.chg60_pct)} &middot; 24h ${pc(m.chg24_pct)}</div>
   <div class="s">Funding ${m.funding_pct==null?'-':`<span class="${m.funding_pct>=0?'up':'dn'}">${m.funding_pct.toFixed(4)}%</span>`}</div></div>`}).join('');
 RULES={};d.rules.forEach(r=>RULES[r.id]=r);
 $('rules').innerHTML=d.rules.length?d.rules.map(r=>`<tr class="${r.enabled?'':'off'}">
   <td><label class="sw"><input type="checkbox" ${r.enabled?'checked':''} onchange="tog(${r.id},this.checked)"><span class="sl"></span></label></td>
   <td><b>${r.coin}</b></td>
   <td>${r.desc} <span class="tag">${r.repeat?'repeat':'once'}</span>${r.note?`<div class="sub" style="margin:0">${r.note}</div>`:''}</td>
   <td class="hide-m sub" style="margin:0">${r.now||''}</td>
   <td class="hide-m sub" style="margin:0">${r.fired_count?r.fired_count+'x, '+ago(r.last_fired):'-'}</td>
   <td style="white-space:nowrap"><button class="del" onclick="edit(${r.id})">Edit</button> <button class="del" onclick="del(${r.id})">Delete</button></td></tr>`).join('')
  :'<tr><td colspan="6" class="sub">No alerts yet - add one above.</td></tr>';
}
async function tog(id,on){await fetch(`/api/alerts/rules/${id}/toggle`,{method:'POST',credentials:'same-origin',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:on})});load()}
async function del(id){if(!confirm('Delete this alert?'))return;
 await fetch(`/api/alerts/rules/${id}`,{method:'DELETE',credentials:'same-origin'});load()}
let RULES={}, EDIT=null;
function resetForm(){EDIT=null;$('add').textContent='Add alert';$('cancel-edit').style.display='none';
 $('v1').value='';$('v2').value='';$('note').value='';$('rep').value='0'}
function edit(id){const r=RULES[id]; if(!r)return; EDIT=id;
 $('coin').value=r.coin;$('kind').value=r.kind;form();
 $('v1').value=r.value;$('v2').value=r.value2==null?'':r.value2;
 if(r.window)$('win').value=String(r.window);
 $('rep').value=r.repeat?'1':'0';$('note').value=r.note||'';
 $('add').textContent='Save changes';$('cancel-edit').style.display='';
 $('msg').textContent='Editing '+r.coin+' alert - change it and tap Save changes.';
 window.scrollTo({top:0,behavior:'smooth'})}
$('cancel-edit').onclick=()=>{resetForm();$('msg').textContent=''};
$('add').onclick=async()=>{
 const body={coin:$('coin').value,kind:$('kind').value,value:$('v1').value,value2:$('v2').value,
  window:$('win').value,repeat:$('rep').value==='1',note:$('note').value};
 if(body.value===''){$('msg').textContent='Enter a value first.';return}
 const url=EDIT?'/api/alerts/rules/'+EDIT:'/api/alerts/rules';
 const j=await (await fetch(url,{method:'POST',credentials:'same-origin',
  headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
 const what=EDIT?'Alert updated':'Alert added';
 $('msg').textContent=j.ok?(j.armed?what+'.':what+' - condition is already true now, so it will ring the next time it happens.'):'Error: '+j.error;
 if(j.ok)resetForm(); load()};
$('ring-btn').onclick=async()=>{const r=await (await fetch('/api/alerts/test',{method:'POST',credentials:'same-origin'})).json();
 $('msg').textContent=r.ok?'Ringing your phone...':'Test failed: '+JSON.stringify(r.error||r.skipped)};
$('stop-btn').onclick=async()=>{const r=await (await fetch('/api/alerts/stop',{method:'POST',credentials:'same-origin'})).json();
 $('msg').textContent=r.ok?'Stopped all ringing alerts.':'Stop failed: '+JSON.stringify(r.error)};
load(); setInterval(load,15000);
</script></body></html>
"""


@alerts_bp.route("/alerts")
def alerts_page():
    return render_template_string(PAGE)


# ---- Floating "Ring my phone" button injected into every page ----
ALERT_BUTTON = """
<div id="ring-btn-wrap" style="position:fixed;left:16px;bottom:16px;z-index:99999;font-family:-apple-system,system-ui,sans-serif;display:flex;gap:8px;align-items:flex-start;flex-direction:column">
  <div style="display:flex;gap:8px">
  <button id="ring-btn" title="Send a test alarm to your phone via Pushover"
    style="background:#e5484d;color:#fff;border:0;border-radius:999px;padding:10px 16px;font-size:14px;font-weight:600;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.4)">
    &#128276; Ring my phone</button>
  <a href="/alerts" title="Set price, % move and funding alerts"
    style="background:#2c3340;color:#fff;text-decoration:none;border-radius:999px;padding:10px 16px;font-size:14px;font-weight:600;box-shadow:0 4px 14px rgba(0,0,0,.4)">
    Alerts</a>
  <a href="/mexc" title="MEXC futures account"
    style="background:#2c3340;color:#fff;text-decoration:none;border-radius:999px;padding:10px 16px;font-size:14px;font-weight:600;box-shadow:0 4px 14px rgba(0,0,0,.4)">
    MEXC</a>
  <button id="ring-stop" title="Stop any alarm still repeating"
    style="background:#2c3340;color:#fff;border:0;border-radius:999px;padding:10px 14px;font-size:14px;font-weight:600;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.4)">Stop</button>
  </div>
  <div id="ring-msg" style="font-size:12px;color:#e6e6e6;background:rgba(0,0,0,.7);padding:4px 8px;border-radius:6px;display:none"></div>
</div>
<script>
(function(){
  var b=document.getElementById('ring-btn'), m=document.getElementById('ring-msg');
  function say(t){ m.textContent=t; m.style.display='block'; }
  document.getElementById('ring-stop').addEventListener('click', async function(){
    try{ var j=await (await fetch('/api/alerts/stop',{method:'POST',credentials:'same-origin'})).json();
      say(j.ok?'Stopped ringing':'Stop failed'); setTimeout(function(){m.style.display='none'},3000);}catch(e){ say('Error: '+e); }
  });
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


# ---- Screen flash: every open page polls for new alerts and flashes red ----
ALERT_FLASH = """
<style>
 @keyframes vaFlash{0%,100%{background:rgba(229,72,77,0)}50%{background:rgba(229,72,77,.55)}}
 #va-flash{position:fixed;inset:0;z-index:100000;pointer-events:none;display:none;animation:vaFlash .8s ease-in-out infinite}
 #va-flash-box{position:fixed;top:20px;left:50%;transform:translateX(-50%);z-index:100001;display:none;
   background:#e5484d;color:#fff;font-family:-apple-system,system-ui,sans-serif;border-radius:12px;
   padding:16px 20px;box-shadow:0 8px 30px rgba(0,0,0,.6);max-width:92vw;min-width:280px}
 #va-flash-box b{display:block;font-size:13px;letter-spacing:.06em;opacity:.9}
 #va-flash-box div{font-size:17px;font-weight:600;margin:6px 0 12px}
 #va-flash-box button{background:#fff;color:#e5484d;border:0;border-radius:8px;padding:9px 14px;font-weight:700;font-size:14px;cursor:pointer;margin-right:6px}
</style>
<div id="va-flash"></div>
<div id="va-flash-box"><b id="va-flash-title">ALERT</b><div id="va-flash-msg"></div>
 <button id="va-flash-ok">OK</button><button id="va-flash-stop">Stop phone ringing</button></div>
<script>
(function(){
  var last=null, title0=document.title, tInt=null;
  var ov=document.getElementById('va-flash'), box=document.getElementById('va-flash-box');
  function stopFlash(){ ov.style.display='none'; box.style.display='none';
    if(tInt){clearInterval(tInt);tInt=null;document.title=title0;} }
  function show(e){
    document.getElementById('va-flash-title').textContent=(e.title||'ALERT')+'  ·  '+new Date(e.ts*1000).toLocaleTimeString();
    document.getElementById('va-flash-msg').textContent=e.message;
    ov.style.display='block'; box.style.display='block';
    if(!tInt){ var on=false; tInt=setInterval(function(){ on=!on; document.title=on?'🚨 '+(e.title||'ALERT'):title0; },700); }
    setTimeout(function(){ ov.style.display='none'; },20000);   // flashing stops after 20s, banner stays until OK
  }
  document.getElementById('va-flash-ok').onclick=stopFlash;
  document.getElementById('va-flash-stop').onclick=function(){
    fetch('/api/alerts/stop',{method:'POST',credentials:'same-origin'}); stopFlash(); };
  async function poll(){
    try{
      var j=await (await fetch('/api/alerts/events?since='+(last||0),{credentials:'same-origin'})).json();
      if(last!==null && j.last<last){ last=j.last; return; }   // server restarted
      if(last!==null && j.events && j.events.length){ show(j.events[j.events.length-1]); }
      last=j.last;
    }catch(e){}
  }
  poll(); setInterval(poll,5000);
})();
</script>
"""


def init_alert_flash(app):
    @app.after_request
    def _inject_alert_flash(resp):
        try:
            if (resp.status_code == 200 and resp.mimetype == "text/html"
                    and not resp.direct_passthrough and not resp.is_streamed):
                html = resp.get_data(as_text=True)
                if "</body>" in html and 'id="va-flash"' not in html:
                    i = html.rfind("</body>")
                    resp.set_data(html[:i] + ALERT_FLASH + html[i:])
        except Exception as e:
            print(f"alert flash inject skipped: {e}")
        return resp
