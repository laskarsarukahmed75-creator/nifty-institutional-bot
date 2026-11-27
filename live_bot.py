# live_bot.py
import time
import threading
import traceback
import logging
from config import Config, now_str
from database import BrainMemoryDB
from brain import AdaptiveBrain
from zones import ZoneEngine, ETFSentinel, MarketDataFetcher
from signals import HybridEngine
from health import SignalHealthCheck, AutoSignalAdopter
from telegram_bot import Telegram

log = logging.getLogger("LiveBot")

class SignalBoardBot:
    def __init__(self, brain, zones, etf, hybrid, fetcher, health,
                 adopter, db, telegram):
        self.brain = brain
        self.zones = zones
        self.etf = etf
        self.hybrid = hybrid
        self.fetcher = fetcher
        self.health = health
        self.adopter = adopter
        self.db = db
        self.telegram = telegram
        self.last_candle_t = {}
        self.running = True
    
    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="SignalLoop").start()
    
    def _loop(self):
        log.info("Live bot loop started")
        while self.running:
            try:
                for coin in Config.PAIRS:
                    self._check_coin(coin)
                self._manage_trades()
                time.sleep(30)
            except Exception as e:
                log.error("Loop err: %s\n%s", e, traceback.format_exc())
                time.sleep(15)
    
    def _check_coin(self, coin):
        c15 = self.fetcher.fetch_latest(coin, Config.ENTRY_TF, 200)
        c1h = self.fetcher.fetch_latest(coin, Config.TREND_TF, 250)
        if not c15 or not c1h:
            return
        last_t = c15[-1].t
        if self.last_candle_t.get(coin) == last_t:
            return
        self.last_candle_t[coin] = last_t
        
        sig = self.hybrid.generate(coin, c15, c1h)
        if not sig:
            return
        
        h = self.health.check_signal(sig, sig["entry"], c15, c1h)
        sig["health_score"] = h["score"]
        self.db.insert_signal(sig)
        self.db.log_health(sig["signal_uid"], h, h["status"])
        self._alert_signal(sig, h)
        self.adopter.try_adopt(sig, h["score"], self.telegram)
    
    def _alert_signal(self, sig, h):
        reasons = "\n".join(f"  • {r}" for r in sig["reasons"])
        msg = (
            f"<b>📊 {sig['coin']} {sig['direction']}</b> [{sig['setup']}]\n"
            f"Entry: <code>{sig['entry']:.2f}</code>\n"
            f"SL: <code>{sig['sl']:.2f}</code>\n"
            f"TP1: <code>{sig['tp1']:.2f}</code> | TP2: <code>{sig['tp2']:.2f}</code> | "
            f"TP3: <code>{sig['tp3']:.2f}</code>\n"
            f"Conf: {sig['confidence']:.0f}% | Health: {h['score']:.0f}/100\n"
            f"<b>Why:</b>\n{reasons}\n"
            f"<a href='{sig['tv_url']}'>📺 Open Chart</a>"
        )
        self.telegram.send(msg)
    
    def _manage_trades(self):
        for t in self.db.get_open_trades():
            try:
                price = self.fetcher.fetch_price(t["coin"])
            except Exception:
                continue
            entry, sl, direction = t["entry"], t["sl"], t["direction"]
            risk = abs(entry - t["orig_sl"])
            if risk <= 0:
                continue
            cur_r = ((price - entry) / risk if direction == "LONG"
                     else (entry - price) / risk)
            
            sl_hit = ((direction == "LONG" and price <= sl) or
                      (direction == "SHORT" and price >= sl))
            if sl_hit:
                pnl_r = ((sl - entry) if direction == "LONG" else (entry - sl)) / risk
                self.db.close_trade(t["trade_id"], round(pnl_r, 2), "sl_hit")
                self.telegram.send(f"🔴 <b>SL Hit</b> {t['trade_id']} {t['coin']} ({pnl_r:.2f}R)")
                self.brain.run_autopsy(t, "sl_hit")
                continue
            
            # BE lock
            if not t["be_locked"] and cur_r >= self.brain.params["be_lock_r"]:
                self.db.update_trade_sl(t["trade_id"], entry, be=True)
                self.telegram.send(f"🔒 <b>BE Lock</b> {t['trade_id']} @ {entry:.2f} (+{cur_r:.2f}R)")
            
            # TPs
            for field, tp_price, tp_r in [("tp1_hit", t["tp1"], 1.0),
                                          ("tp2_hit", t["tp2"], 1.8),
                                          ("tp3_hit", t["tp3"], 3.0)]:
                if t[field]:
                    continue
                hit = ((direction == "LONG" and price >= tp_price) or
                       (direction == "SHORT" and price <= tp_price))
                if hit:
                    self.db.update_trade_tp(t["trade_id"], field)
                    if field == "tp1_hit":
                        self.db.update_trade_sl(t["trade_id"], entry, be=True)
                    elif field == "tp2_hit":
                        lock = entry + (risk * 0.5 if direction == "LONG" else -risk * 0.5)
                        self.db.update_trade_sl(t["trade_id"], lock)
                    elif field == "tp3_hit":
                        lock = entry + (risk * 1.5 if direction == "LONG" else -risk * 1.5)
                        self.db.update_trade_sl(t["trade_id"], lock)
                    self.telegram.send(f"🎯 <b>{field.upper()}</b> {t['trade_id']} @ +{tp_r:.1f}R")
            
            # Trailing SL
            if t["tp1_hit"] and t["tp2_hit"]:
                atr = t.get("atr", risk * 0.5) or risk * 0.5
                if direction == "LONG":
                    nt = price - atr * 1.5
                    if nt > t["sl"]:
                        self.db.update_trade_sl(t["trade_id"], nt)
                else:
                    nt = price + atr * 1.5
                    if nt < t["sl"]:
                        self.db.update_trade_sl(t["trade_id"], nt)
    
    def health_check_all(self):
        for sig in self.db.get_live_signals():
            try:
                c15 = self.fetcher.fetch_latest(sig["coin"], Config.ENTRY_TF, 200)
                c1h = self.fetcher.fetch_latest(sig["coin"], Config.TREND_TF, 250)
                price = self.fetcher.fetch_price(sig["coin"])
                h = self.health.check_signal(sig, price, c15, c1h)
                self.db.log_health(sig["signal_uid"], h, h["status"])
                if h["status"] == "DEAD":
                    self.telegram.send(
                        f"💀 <b>Signal DEAD</b> {sig['coin']} health {h['score']:.0f}/100"
                    )
            except Exception as e:
                log.warning("Health chk err: %s", e)
    
    def rescan_zones(self):
        for coin in Config.PAIRS:
            try:
                c1h = self.fetcher.fetch_latest(coin, Config.TREND_TF, 250)
                self.zones.detect(coin, Config.TREND_TF, c1h)
            except Exception:
                pass
    
    def daily_report(self):
        s = self.db.stats_overall()
        self.telegram.send(
            f"📋 <b>Daily Report</b>\n"
            f"Trades: {s['total']} | WR: {s['win_rate']}% | Total R: {s['total_r']}"
        )
