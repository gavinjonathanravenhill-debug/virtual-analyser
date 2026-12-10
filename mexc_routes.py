"""
mexc_routes.py - /mexc page: control your MEXC futures account from the site.

Register in app.py (behind the site password):
    from mexc_routes import mexc_bp
    app.register_blueprint(mexc_bp)

All write actions need the header X-VA-Trade: 1 and a JSON body, so another
website can't trigger trades with your saved site login (CSRF guard).
"""
from flask import Blueprint, jsonify, request, render_template_string

import mexc_trade as mx

mexc_bp = Blueprint("mexc", __name__)


def _guard():
    if request.headers.get("X-VA-Trade") != "1" or not request.is_json:
        return jsonify({"ok": False, "error": "blocked"}), 403
    return None


def _run(fn):
    try:
        return jsonify({"ok": True, "data": fn()})
    except mx.MexcError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 500


@mexc_bp.route("/api/mexc/account")
def account():
    def f():
        out = {"assets": mx.assets(), "positions": mx.positions(), "orders": [], "tpsl": []}
        try:
            out["orders"] = mx.open_orders()
        except Exception as e:
            out["orders_error"] = str(e)
        try:
            out["tpsl"] = mx.open_tpsl()
        except Exception as e:
            out["tpsl_error"] = str(e)
        return out
    return _run(f)


@mexc_bp.route("/api/mexc/summary")
def mexc_summary():
    return _run(mx.summary)


@mexc_bp.route("/api/mexc/ticker/<symbol>")
def tick(symbol):
    return _run(lambda: {"ticker": mx.ticker(symbol), "contract": {
        k: mx.contract(symbol).get(k) for k in ("contractSize", "minVol", "volUnit", "maxLeverage",
                                                  "priceUnit")}})


@mexc_bp.route("/api/mexc/order", methods=["POST"])
def order():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    return _run(lambda: mx.place_order(d.get("symbol"), d.get("direction"), d.get("usdt"),
                                       d.get("leverage", 10), d.get("type", "market"),
                                       d.get("price"), d.get("openType", 1),
                                       d.get("sl"), d.get("tp")))


@mexc_bp.route("/api/mexc/close", methods=["POST"])
def close():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    return _run(lambda: mx.close_position(d.get("positionId"), d.get("vol")))


@mexc_bp.route("/api/mexc/tpsl", methods=["POST"])
def tpsl():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    return _run(lambda: mx.set_tpsl(d.get("positionId"), d.get("sl"), d.get("tp")))


@mexc_bp.route("/api/mexc/tpsl/cancel", methods=["POST"])
def tpsl_cancel():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    return _run(lambda: mx.cancel_tpsl(d.get("symbol"), d.get("id")))


@mexc_bp.route("/api/mexc/cancel", methods=["POST"])
def cancel():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    if d.get("all"):
        return _run(lambda: mx.cancel_all(d.get("symbol", "")))
    return _run(lambda: mx.cancel_order(d.get("orderId")))


@mexc_bp.route("/api/mexc/leverage", methods=["POST"])
def leverage():
    g = _guard()
    if g:
        return g
    d = request.get_json()
    return _run(lambda: mx.change_leverage(d.get("positionId"), d.get("leverage")))


PAGE = r"""
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MEXC Futures</title>
<style>
 *{box-sizing:border-box}
 body{background:#12151c;color:#e6e6e6;font-family:-apple-system,system-ui,sans-serif;margin:0 auto;padding:18px;max-width:1100px}
 a{color:#7cc4ff} h2{margin:0} h3{margin:0 0 10px;font-size:15px;color:#8a93a6;font-weight:600}
 .sub{color:#8a93a6;font-size:13px}
 .card{background:#1b2029;border-radius:10px;padding:14px;margin-bottom:14px}
 .row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
 .tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0}
 .tile{background:#1b2029;border-radius:10px;padding:10px 12px}.tile b{font-size:12px;color:#8a93a6}.tile div{font-size:19px;font-weight:600}
 input,select{background:#12151c;color:#e6e6e6;border:1px solid #2c3340;border-radius:8px;padding:9px;font-size:15px}
 input{width:110px} input.sm{width:90px;padding:6px;font-size:13px}
 button{border:0;border-radius:8px;padding:10px 14px;font-size:14px;font-weight:600;cursor:pointer;color:#fff;background:#2c3340}
 button:disabled{opacity:.5}
 .long{background:#30a46c}.short{background:#e5484d}.sel{outline:2px solid #7cc4ff}
 .q{padding:7px 12px}
 .up{color:#30a46c}.dn{color:#e5484d}
 table{width:100%;border-collapse:collapse;font-size:13px}
 th,td{text-align:left;padding:7px 5px;border-bottom:1px solid #232a35;white-space:nowrap}
 th{color:#8a93a6;font-weight:500;font-size:12px}
 .tw{overflow-x:auto}
 #msg{font-size:13px;margin-top:8px;min-height:18px}
 .err{color:#e5484d}.ok{color:#30a46c}
 @media(max-width:700px){.tiles{grid-template-columns:repeat(2,1fr)}}
</style></head><body>
<div class="row" style="justify-content:space-between">
 <div><h2>MEXC Futures</h2><div class="sub">Live account control &middot; <a href="/">&larr; Dashboard</a> &middot; <a href="/alerts">Alerts</a></div></div>
 <div class="sub" id="upd"></div>
</div>

<div class="tiles">
 <div class="tile"><b>Equity</b><div id="eq">-</div></div>
 <div class="tile"><b>Available</b><div id="av">-</div></div>
 <div class="tile"><b>In positions</b><div id="pm">-</div></div>
 <div class="tile"><b>Unrealised PnL</b><div id="up">-</div></div>
</div>

<div class="card">
 <h3>New order</h3>
 <div class="row">
  <button class="q" onclick="sym('BTC')">BTC</button><button class="q" onclick="sym('ETH')">ETH</button><button class="q" onclick="sym('SOL')">SOL</button>
  <input id="symbol" value="BTC_USDT" style="width:130px">
  <span class="sub" id="last"></span>
 </div>
 <div class="row" style="margin-top:10px">
  <select id="otype" onchange="$('price').style.display=this.value==='limit'?'':'none'"><option value="market">Market</option><option value="limit">Limit</option></select>
  <input id="price" type="number" step="any" placeholder="Limit price" style="display:none">
  <input id="usdt" type="number" step="any" placeholder="Size USDT">
  <select id="lev"><option>2</option><option>3</option><option>5</option><option selected>10</option><option>15</option><option>20</option><option>25</option><option>50</option><option>75</option><option>100</option></select><span class="sub">x</span>
  <select id="mode"><option value="1">Isolated</option><option value="2">Cross</option></select>
 </div>
 <div class="row" style="margin-top:10px">
  <input id="sl" type="number" step="any" placeholder="Stop-loss">
  <input id="tp" type="number" step="any" placeholder="Take-profit">
  <span class="sub" id="calc"></span>
 </div>
 <div class="row" style="margin-top:12px">
  <button class="long" id="bl" onclick="place('long')" style="flex:1;padding:13px">Open LONG</button>
  <button class="short" id="bs" onclick="place('short')" style="flex:1;padding:13px">Open SHORT</button>
 </div>
 <div id="msg"></div>
</div>

<div class="card"><h3>Open positions</h3><div class="tw"><table>
 <thead><tr><th>Contract</th><th>Side</th><th>Size</th><th>Entry</th><th>Mark</th><th>Liq</th><th>uPnL</th><th>TP / SL</th><th></th></tr></thead>
 <tbody id="pos"><tr><td colspan="9" class="sub">Loading...</td></tr></tbody></table></div></div>

<div class="card"><div class="row" style="justify-content:space-between"><h3>Open orders</h3>
 <button onclick="cancelAll()" style="padding:6px 10px;font-size:12px">Cancel all</button></div>
 <div class="tw"><table><thead><tr><th>Contract</th><th>Side</th><th>Type</th><th>Price</th><th>Vol</th><th>Filled</th><th></th></tr></thead>
 <tbody id="ord"></tbody></table></div></div>

<div class="card"><h3>TP / SL orders</h3><div class="tw"><table>
 <thead><tr><th>Contract</th><th>Position</th><th>Take-profit</th><th>Stop-loss</th><th>Vol</th><th></th></tr></thead>
 <tbody id="tps"></tbody></table></div></div>

<script>
const $=id=>document.getElementById(id);
const SIDE={1:'Open long',2:'Close short',3:'Open short',4:'Close long'};
let busy=false, posCache={};
function f(n,d){if(n==null||n==='')return '-';n=+n;const a=Math.abs(n);return n.toLocaleString(undefined,{maximumFractionDigits:d!=null?d:(a>=1000?1:a>=1?3:6)})}
function pc(n){return n==null?'-':`<span class="${n>=0?'up':'dn'}">${n>=0?'+':''}${f(n,2)}</span>`}
function say(t,cls){$('msg').innerHTML=`<span class="${cls||''}">${t}</span>`}
async function post(url,body){
 const r=await fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-VA-Trade':'1'},body:JSON.stringify(body)});
 return r.json();
}
function sym(c){$('symbol').value=c+'_USDT';ticker()}
async function ticker(){
 try{const j=await (await fetch('/api/mexc/ticker/'+encodeURIComponent($('symbol').value),{credentials:'same-origin'})).json();
  if(!j.ok){$('last').textContent=j.error;return}
  const t=j.data.ticker;$('last').innerHTML=`Last ${f(t.lastPrice)} &middot; funding ${(t.fundingRate*100).toFixed(4)}% &middot; max ${j.data.contract.maxLeverage}x`;
  window._last=+t.lastPrice; calc();
 }catch(e){}
}
function calc(){const u=+$('usdt').value,l=+$('lev').value;$('calc').textContent=u?`Margin ~${f(u/l,2)} USDT`:''}
$('usdt').oninput=calc;$('lev').onchange=calc;$('symbol').onchange=ticker;
async function place(dir){
 if(busy)return;
 const usdt=$('usdt').value; if(!usdt){say('Enter a size in USDT','err');return}
 busy=true;$('bl').disabled=$('bs').disabled=true;say('Sending...');
 const j=await post('/api/mexc/order',{symbol:$('symbol').value,direction:dir,usdt:+usdt,leverage:+$('lev').value,
  type:$('otype').value,price:$('price').value||null,openType:+$('mode').value,sl:$('sl').value||null,tp:$('tp').value||null});
 busy=false;$('bl').disabled=$('bs').disabled=false;
 say(j.ok?`${dir.toUpperCase()} sent: ${j.data.vol} contracts @ ~${f(j.data.price)} (order ${j.data.order&&j.data.order.orderId||''})`:'Rejected: '+j.error, j.ok?'ok':'err');
 load();
}
async function closePos(id,half){
 const p=posCache[id]; const vol=half?Math.floor(p.holdVol/2*1e8)/1e8:null;
 say('Closing...'); const j=await post('/api/mexc/close',{positionId:id,vol});
 say(j.ok?(half?'Closed half':'Position closed'):'Close failed: '+j.error, j.ok?'ok':'err'); load();
}
async function setTpsl(id){
 const sl=$('sl_'+id).value,tp=$('tp_'+id).value; if(!sl&&!tp){say('Enter a TP and/or SL price','err');return}
 const j=await post('/api/mexc/tpsl',{positionId:id,sl:sl||null,tp:tp||null});
 say(j.ok?'TP/SL set':'TP/SL failed: '+j.error, j.ok?'ok':'err'); load();
}
async function cancelOrder(id){const j=await post('/api/mexc/cancel',{orderId:id});say(j.ok?'Order cancelled':'Cancel failed: '+j.error,j.ok?'ok':'err');load()}
async function cancelAll(){if(!confirm('Cancel ALL open orders?'))return;const j=await post('/api/mexc/cancel',{all:true});say(j.ok?'All orders cancelled':'Failed: '+j.error,j.ok?'ok':'err');load()}
async function cancelTp(sym,id){const j=await post('/api/mexc/tpsl/cancel',{symbol:sym,id});say(j.ok?'TP/SL cancelled':'Failed: '+j.error,j.ok?'ok':'err');load()}
async function load(){
 let j; try{j=await (await fetch('/api/mexc/account',{credentials:'same-origin'})).json()}catch(e){$('upd').textContent='offline';return}
 if(!j.ok){$('pos').innerHTML=`<tr><td colspan="9" class="err">${j.error}</td></tr>`;return}
 const d=j.data, u=(d.assets||[]).find(a=>a.currency==='USDT')||{};
 $('eq').textContent=f(u.equity,2);$('av').textContent=f(u.availableBalance,2);$('pm').textContent=f(u.positionMargin,2);
 $('up').innerHTML=pc((d.positions||[]).reduce((s,p)=>s+(p.upnl||0),0));
 const tpByPos={};(d.tpsl||[]).forEach(t=>{tpByPos[t.positionId]=t});
 posCache={};(d.positions||[]).forEach(p=>posCache[p.positionId]=p);
 if(!$('pos').contains(document.activeElement)) $('pos').innerHTML=(d.positions||[]).length?d.positions.map(p=>{const t=tpByPos[p.positionId]||{};return `<tr>
  <td><b>${p.symbol}</b> <span class="sub">${p.leverage}x ${p.openType==1?'iso':'cross'}</span></td>
  <td class="${p.side==='LONG'?'up':'dn'}">${p.side}</td><td>${f(p.holdVol)} <span class="sub">(${f(p.notional,0)}$)</span></td>
  <td>${f(p.holdAvgPrice)}</td><td>${f(p.mark)}</td><td>${f(p.liquidatePrice)}</td>
  <td>${pc(p.upnl)} <span class="sub">${p.roe==null?'':f(p.roe,1)+'%'}</span></td>
  <td><input class="sm" id="tp_${p.positionId}" type="number" step="any" placeholder="TP" value="${t.takeProfitPrice||''}">
      <input class="sm" id="sl_${p.positionId}" type="number" step="any" placeholder="SL" value="${t.stopLossPrice||''}">
      <button onclick="setTpsl(${p.positionId})" style="padding:6px 9px;font-size:12px">Set</button></td>
  <td><button class="short" onclick="closePos(${p.positionId},true)" style="padding:6px 9px;font-size:12px">Close 50%</button>
      <button class="short" onclick="closePos(${p.positionId})" style="padding:6px 9px;font-size:12px">Close</button></td></tr>`}).join('')
  :'<tr><td colspan="9" class="sub">No open positions</td></tr>';
 $('ord').innerHTML=(d.orders||[]).length?d.orders.map(o=>`<tr><td>${o.symbol}</td><td>${SIDE[o.side]||o.side}</td>
  <td>${o.orderType==5?'Market':'Limit'}</td><td>${f(o.price)}</td><td>${f(o.vol)}</td><td>${f(o.dealVol)}</td>
  <td><button onclick="cancelOrder('${o.orderId}')" style="padding:6px 9px;font-size:12px">Cancel</button></td></tr>`).join('')
  :`<tr><td colspan="7" class="sub">${d.orders_error||'No open orders'}</td></tr>`;
 $('tps').innerHTML=(d.tpsl||[]).length?d.tpsl.map(t=>`<tr><td>${t.symbol}</td><td>${t.positionType==1?'Long':'Short'}</td>
  <td>${f(t.takeProfitPrice)}</td><td>${f(t.stopLossPrice)}</td><td>${f(t.vol)}</td>
  <td><button onclick="cancelTp('${t.symbol}','${t.id}')" style="padding:6px 9px;font-size:12px">Cancel</button></td></tr>`).join('')
  :`<tr><td colspan="6" class="sub">${d.tpsl_error||'No TP/SL orders'}</td></tr>`;
 $('upd').textContent='Updated '+new Date().toLocaleTimeString();
}
ticker(); load(); setInterval(load,5000); setInterval(ticker,10000);
</script></body></html>
"""


@mexc_bp.route("/mexc")
def page():
    return render_template_string(PAGE)
