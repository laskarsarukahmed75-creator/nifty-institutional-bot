# dashboard_html.py
DASHBOARD_HTML = """
<!DOCTYPE html>
<html>
<head>
<title>SignalBoard Ultra V2</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<style>
body{background:#0a0e17;color:#e6e6e6;font-family:Inter,sans-serif;padding-bottom:80px}
.topbar{background:#0d1424;padding:14px;border-bottom:1px solid #1f2a44;display:flex;gap:12px;flex-wrap:wrap}
h1{color:#00ff88;font-size:20px}
.pill{background:#15203a;padding:4px 10px;border-radius:12px;font-size:12px;color:#9fb0cc}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;padding:16px}
.card{background:#0d1424;border:1px solid #1f2a44;border-radius:10px;padding:14px}
.card h2{color:#00d9ff;font-size:14px;margin-bottom:10px;text-transform:uppercase}
.sig{border-left:3px solid #00ff88;padding:8px 10px;background:#0f1a2e;border-radius:6px;margin-bottom:8px}
.sig.short{border-left-color:#ff3366}
.row{display:flex;justify-content:space-between;font-size:12px;margin:3px 0}
code{color:#ffd700;font-family:monospace}
.why{margin-top:6px;font-size:11px;color:#9fb0cc}
.why summary{cursor:pointer;color:#00d9ff}
.btn{background:#1a2647;color:#e6e6e6;border:1px solid #2a3a5c;padding:5px 10px;border-radius:5px;font-size:11px;cursor:pointer;margin-right:5px}
.btn-red{background:#4a1524}
.btn-green{background:#124a2c}
.control{position:fixed;bottom:0;left:0;right:0;background:#0d1424;border-top:1px solid #1f2a44;padding:10px;display:flex;gap:8px;flex-wrap:wrap}
.metric{font-size:22px;color:#ffd700;font-weight:700}
</style>
</head>
<body>
<div class="topbar">
  <h1>🟢 SIGNALBOARD ULTRA V2</h1>
  <span class="pill">BTC/USDC</span><span class="pill">ETH/USDC</span><span class="pill">SOL/USDC</span>
  <span class="pill" id="brain-iq">IQ: --</span>
  <span class="pill" id="uptime">Uptime: --</span>
</div>
<div class="grid">
  <div class="card"><h2>📊 Live Signals</h2><div id="signals">Loading…</div></div>
  <div class="card"><h2>🧠 Brain Status</h2><div id="brain">Loading…</div></div>
  <div class="card"><h2>🆕 SOL ETF Sentinel</h2><div id="etf">Loading…</div></div>
  <div class="card"><h2>🩺 Health Summary</h2><div id="health-summary">Loading…</div></div>
  <div class="card"><h2>🎯 Zones (1H)</h2><div id="zones">Loading…</div></div>
  <div class="card"><h2>📈 Active Trades</h2><div id="trades">Loading…</div></div>
  <div class="card"><h2>📋 Backtest</h2><div id="backtest">Click Run Backtest</div></div>
  <div class="card"><h2>⚙️ System</h2><div id="system">Loading…</div></div>
</div>
<div class="control">
  <button class="btn" onclick="refreshAll()">🔄 Refresh</button>
  <button class="btn btn-green" onclick="runBacktest()">📊 Backtest</button>
  <button class="btn btn-red" onclick="cancelAll()">❌ Cancel All</button>
  <input id="secret-input" placeholder="ADMIN_SECRET" style="background:#15203a;border:1px solid #2a3a5c;color:#fff;padding:5px;border-radius:5px"/>
</div>
<script>
function secret(){return document.getElementById('secret-input').value;}
async function gj(p){try{const r=await fetch(p,{headers:{'X-Admin-Secret':secret()}});return await r.json();}catch(e){return{error:String(e)};}}
async function pj(p){try{const r=await fetch(p,{method:'POST',headers:{'X-Admin-Secret':secret(),'Content-Type':'application/json'},body:'{}'});return await r.json();}catch(e){return{error:String(e)};}}

async function loadSignals(){
  const d = await gj('/api/signals');
  const el = document.getElementById('signals');
  if(!d.signals || !d.signals.length){el.innerHTML='<div style="color:#666">No live signals</div>';return;}
  el.innerHTML = d.signals.map(s=>`
    <div class="sig ${s.direction==='SHORT'?'short':''}">
      <div class="row"><b>${s.coin} ${s.direction}</b><span>${s.health_score.toFixed(0)}/100</span></div>
      <div class="row"><span>Entry ${s.entry}</span><span>SL ${s.sl}</span></div>
      <div class="row"><span>TP1 ${s.tp1}</span><span>TP2 ${s.tp2}</span><span>TP3 ${s.tp3}</span></div>
      <div class="row"><span>${s.confidence.toFixed(0)}%</span><span>${s.setup}</span>
        <a href="${s.tv_url}" target="_blank" style="color:#00d9ff">📺</a></div>
      <details class="why"><summary>Why? ▾</summary>
        ${(s.reasons||[]).map(r=>`<div>• ${r}</div>`).join('')}</details>
    </div>`).join('');
}

async function loadBrain(){
  const d = await gj('/api/brain/status');
  document.getElementById('brain-iq').textContent = 'IQ: ' + (d.brain_iq ?? '--');
  document.getElementById('brain').innerHTML = `
    <div>IQ: <span class="metric">${d.brain_iq}</span></div>
    <div>Pre-trained: ${d.pretrained?'✅':'❌'}</div>
    <div>Weight: ${d.live_weight}x</div>
    <div>Shadow: ${(d.shadowed_setups||[]).join(', ')||'none'}</div>
    <div>BE lock: ${d.params?.be_lock_r}R | Conf floor: ${d.params?.confidence_floor}%</div>`;
}

async function loadETF(){
  const d = await gj('/api/system/health');
  const e = d.etf || {};
  document.getElementById('etf').innerHTML = `
    <div>Net: <span class="metric">${e.net_flow_m ?? 0}M</span></div>
    <div>Sent: ${e.score ?? 0}</div>
    <div>SOL LONG: ${(e.net_flow_m??0)>-10?'✅':'❌'}</div>`;
}

async function loadHealth(){
  const d = await gj('/api/signals');
  const c = {H:0,W:0,D:0};
  (d.signals||[]).forEach(s=>{
    if(s.health_score>=65)c.H++;else if(s.health_score>=40)c.W++;else c.D++;});
  document.getElementById('health-summary').innerHTML=`
    <div>🟢 ${c.H} | 🟡 ${c.W} | 🔴 ${c.D}</div>
    <div style="font-size:11px;color:#666">Auto 5-min</div>`;
}

async function loadZones(){
  const d = await gj('/api/zones');
  const el = document.getElementById('zones');
  if(!d.zones){el.textContent='No zones';return;}
  el.innerHTML = Object.entries(d.zones).map(([c,zs])=>`
    <div><b>${c}</b>: ${zs.map(z=>`<span style="color:${z.kind==='GREEN'?'#00ff88':'#ff3366'}">${z.low.toFixed(1)}-${z.high.toFixed(1)}</span>`).join(' ')||'—'}</div>`).join('');
}

async function loadTrades(){
  const d = await gj('/api/trades/active');
  const el = document.getElementById('trades');
  if(!d.trades||!d.trades.length){el.innerHTML='<div style="color:#666">None</div>';return;}
  el.innerHTML = d.trades.map(t=>`
    <div class="sig ${t.direction==='SHORT'?'short':''}">
      <div class="row"><b>${t.trade_id} ${t.coin} ${t.direction}</b>${t.be_locked?'🔒':''}</div>
      <div class="row"><span>Entry ${t.entry}</span><span>SL ${t.sl}</span></div>
      <div class="row">
        <span>TP1 ${t.tp1_hit?'✅':'⏳'}</span><span>TP2 ${t.tp2_hit?'✅':'⏳'}</span><span>TP3 ${t.tp3_hit?'✅':'⏳'}</span>
        <button class="btn btn-red" onclick="cancelTrade('${t.trade_id}')">Cancel</button>
      </div></div>`).join('');
}

async function loadSystem(){
  const d = await gj('/api/system/health');
  document.getElementById('system').innerHTML=`
    <div>Mongo: ${d.mongo_ok?'✅':'⚠️'} | TG: ${d.telegram_ok?'✅':'⚠️'}</div>
    <div>Uptime: ${d.uptime_h}h</div>`;
  document.getElementById('uptime').textContent='Uptime: '+d.uptime_h+'h';
}

async function refreshAll(){await Promise.all([loadSignals(),loadBrain(),loadETF(),loadHealth(),loadZones(),loadTrades(),loadSystem()]);}

async function cancelTrade(id){
  if(!confirm('Cancel '+id+'?'))return;
  await pj('/api/trades/'+id+'/cancel');refreshAll();
}
async function cancelAll(){
  if(!confirm('Cancel ALL?'))return;
  await pj('/api/trades/cancel_all');refreshAll();
}
async function runBacktest(){
  document.getElementById('backtest').textContent='Running…';
  const r=await pj('/api/backtest/run');
  if(r.ok){
    const x=r.result;
    document.getElementById('backtest').innerHTML=`
      <div>Trades: <span class="metric">${x.total_trades}</span></div>
      <div>WR: ${x.win_rate}% | PF: ${x.profit_factor}</div>
      <div>DD: ${x.max_drawdown_r}R | Sharpe: ${x.sharpe}</div>
      <div>Total R: ${x.total_r}</div>`;
  }else document.getElementById('backtest').textContent=JSON.stringify(r);
}
refreshAll();
setInterval(refreshAll,5000);
</script>
</body>
</html>
"""
