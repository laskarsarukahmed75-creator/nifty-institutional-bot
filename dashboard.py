# dashboard.py
import time
import threading
from flask import Flask, jsonify, request, render_template_string, redirect, abort
from config import Config, now_str

app = Flask(__name__)
COMPONENTS = {}

def _auth():
    token = request.headers.get("X-Admin-Secret") or request.args.get("secret")
    if token != Config.ADMIN_SECRET:
        abort(401)


# ↓↓↓ YAHAN DASHBOARD_HTML paste karo (jo neeche diya hai) ↓↓↓
from dashboard_html import DASHBOARD_HTML


@app.route("/")
def root():
    return redirect("/dashboard")

@app.route("/dashboard")
def dashboard():
    return render_template_string(DASHBOARD_HTML)

@app.route("/health")
def health_ping():
    return jsonify({"ok": True, "ts": now_str()})

@app.route("/api/signals")
def api_signals():
    return jsonify({"signals": COMPONENTS["db"].get_live_signals()})

@app.route("/api/trades/active")
def api_trades_active():
    return jsonify({"trades": COMPONENTS["db"].get_open_trades()})

@app.route("/api/brain/status")
def api_brain():
    return jsonify(COMPONENTS["brain"].status())

@app.route("/api/zones")
def api_zones():
    out = {}
    for coin in Config.PAIRS:
        zs = COMPONENTS["zones"].get_zones(coin, Config.TREND_TF)
        out[coin] = [{"kind": z.kind, "low": z.low, "high": z.high,
                      "touches": z.touches, "strength": z.strength} for z in zs]
    return jsonify({"zones": out})

@app.route("/api/system/health")
def api_sys_health():
    start = COMPONENTS.get("start_ts", time.time())
    return jsonify({
        "ws_ok": True,
        "mongo_ok": bool(COMPONENTS["db"].mongo),
        "telegram_ok": COMPONENTS["telegram"].enabled,
        "etf": COMPONENTS["etf"].status(),
        "uptime_h": round((time.time() - start) / 3600, 2),
        "last_health_check": COMPONENTS.get("last_health_ts", 0),
    })

@app.route("/api/trades/<trade_id>/cancel", methods=["POST"])
def api_cancel_trade(trade_id):
    _auth()
    COMPONENTS["db"].cancel_trade(trade_id)
    COMPONENTS["telegram"].send(f"❌ Trade cancelled: {trade_id}")
    return jsonify({"ok": True})

@app.route("/api/trades/cancel_all", methods=["POST"])
def api_cancel_all():
    _auth()
    for t in COMPONENTS["db"].get_open_trades():
        COMPONENTS["db"].cancel_trade(t["trade_id"])
    COMPONENTS["telegram"].send("❌ All open trades cancelled")
    return jsonify({"ok": True})

@app.route("/api/backtest/run", methods=["POST"])
def api_backtest():
    _auth()
    return jsonify({"ok": True, "result": COMPONENTS["backtest"].run_30d()})

@app.route("/api/brain/retrain", methods=["POST"])
def api_retrain():
    _auth()
    threading.Thread(
        target=lambda: COMPONENTS["brain"].pretrain_30d(
            COMPONENTS["fetcher"], COMPONENTS["zones"], COMPONENTS["hybrid"]
        ), daemon=True).start()
    return jsonify({"ok": True, "msg": "Retrain started"})
