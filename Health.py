# health.py
import time
import logging
from config import Config
from brain import AdaptiveBrain
from zones import ZoneEngine, ETFSentinel, MarketDataFetcher, Candle

log = logging.getLogger("Health")

class SignalHealthCheck:
    def __init__(self, brain, zones, etf, hybrid, fetcher):
        self.brain = brain
        self.zones = zones
        self.etf = etf
        self.hybrid = hybrid
        self.fetcher = fetcher
    
    def check_signal(self, sig, current_price, c15, c1h):
        # F1: Zone valid
        f1 = 50.0
        zones = self.zones.get_zones(sig["coin"], Config.ENTRY_TF)
        if zones:
            rel = [z for z in zones if z.kind ==
                   ("GREEN" if sig["direction"] == "LONG" else "RED")]
            if rel:
                z = rel[0]
                f1 = 0 if z.broken else min(100, 60 + z.strength * 0.4)
        
        # F2: Trend intact
        ema50 = self.hybrid._ema([c.c for c in c1h], 50)
        ema200 = self.hybrid._ema([c.c for c in c1h], 200)
        f2 = 20
        if ema50 and ema200:
            if (sig["direction"] == "LONG" and ema50 > ema200) or \
               (sig["direction"] == "SHORT" and ema50 < ema200):
                f2 = 100
        
        # F3: Volume
        if len(c15) >= 20:
            vm = sum(c.v for c in c15[-20:]) / 20
            ratio = c15[-1].v / max(vm, 1e-9)
            f3 = 100 if ratio > 1.2 else 75 if ratio > 1.0 else 50 if ratio > 0.8 else 20
        else:
            f3 = 50
        
        # F4: ETF
        if sig["coin"] == "SOLUSDC":
            e = self.etf.status()
            nf = e["net_flow_m"]
            f4 = 100 if nf > 5 else 70 if nf > -5 else 40 if nf > -10 else 0
        else:
            f4 = 100
        
        # F5: Brain confidence
        card = self.brain.db.get_scorecard(sig["setup"], sig["coin"])
        if card:
            wr = card["win_rate"]
            f5 = 100 if wr >= 55 else 70 if wr >= 45 else 50 if wr >= 40 else 30
        else:
            f5 = 60
        
        # F6: Price drift
        entry, sl = sig["entry"], sig["sl"]
        risk = abs(entry - sl)
        drift_r = abs(current_price - entry) / max(risk, 1e-9)
        f6 = 100 if drift_r <= 0.2 else 70 if drift_r <= 0.5 else 40 if drift_r <= 1.0 else 10
        
        score = f1*0.25 + f2*0.20 + f3*0.15 + f4*0.15 + f5*0.15 + f6*0.10
        status = ("HEALTHY" if score >= Config.HEALTH_WEAK_THRESHOLD
                  else "WEAKENING" if score >= Config.HEALTH_DEAD_THRESHOLD
                  else "DEAD")
        return {"score": round(score, 1), "f1": round(f1, 1), "f2": round(f2, 1),
                "f3": round(f3, 1), "f4": round(f4, 1), "f5": round(f5, 1),
                "f6": round(f6, 1), "status": status}


class AutoSignalAdopter:
    def __init__(self, db, health):
        self.db = db
        self.health = health
        self.enabled = Config.AUTO_ADOPT_ENABLED
    
    def try_adopt(self, sig, health_score, telegram):
        if not self.enabled:
            return None
        if health_score < Config.AUTO_ADOPT_MIN_HEALTH:
            return None
        if sig["confidence"] < Config.AUTO_ADOPT_MIN_CONF:
            return None
        
        open_trades = self.db.get_open_trades()
        if any(t["coin"] == sig["coin"] for t in open_trades):
            return None
        
        trade_id = f"T-{int(time.time())}"
        trade = {
            "trade_id": trade_id, "signal_uid": sig["signal_uid"],
            "coin": sig["coin"], "direction": sig["direction"],
            "entry": sig["entry"], "sl": sig["sl"], "orig_sl": sig["sl"],
            "tp1": sig["tp1"], "tp2": sig["tp2"], "tp3": sig["tp3"],
            "tp4": sig["tp4"], "adopted_by": "bot",
        }
        self.db.insert_trade(trade)
        self.db.update_signal_state(sig["signal_uid"], "adopted")
        log.info("Auto-adopted %s %s @ %.2f", trade_id, sig["coin"], sig["entry"])
        if telegram:
            telegram.send(
                f"🤖 <b>Bot ne khud trade adopt ki</b>\n"
                f"ID: <code>{trade_id}</code>\n"
                f"{sig['coin']} {sig['direction']} @ {sig['entry']:.2f}\n"
                f"Health: {health_score:.0f}/100 | Conf: {sig['confidence']:.0f}%"
            )
        return trade_id
