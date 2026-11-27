# brain.py
import threading
import time
import logging
import traceback
from typing import Dict, List, Tuple, Any
from config import Config, now_str
from database import BrainMemoryDB

log = logging.getLogger("Brain")

class AdaptiveBrain:
    def __init__(self, db: BrainMemoryDB):
        self.db = db
        self.params = {
            "be_lock_r": 0.75,
            "wick_filter": 0.0,
            "confidence_floor": Config.MIN_CONFIDENCE,
            "rr_floor": Config.MIN_RR,
        }
        self.pretrained = False
        self.last_pretrain = None
        self.brain_iq = 50.0
        self.live_weight = 3.0
        self.lock = threading.RLock()
    
    def pretrain_30d(self, fetcher, zone_engine, signal_engine):
        """30-day historical replay."""
        log.info("Pre-training START")
        total = 0
        for coin in Config.PAIRS:
            try:
                c15 = fetcher.fetch_historical(coin, Config.ENTRY_TF, 2880)
                c1h = fetcher.fetch_historical(coin, Config.TREND_TF, 720)
                outcomes = signal_engine.simulate_history(coin, c15, c1h, zone_engine)
                total += len(outcomes)
                self._update_scorecard_batch(outcomes)
                log.info("  %s: %d sim trades", coin, len(outcomes))
            except Exception as e:
                log.error("  Pre-train %s failed: %s", coin, e)
        self.pretrained = True
        self.last_pretrain = now_str()
        self._recalc_iq()
        log.info("Pre-training DONE. Total: %d | IQ: %.1f", total, self.brain_iq)
    
    def _update_scorecard_batch(self, outcomes):
        agg = {}
        for o in outcomes:
            key = (o["setup"], o["coin"])
            agg.setdefault(key, []).append(o["pnl_r"])
        for (setup, coin), rs in agg.items():
            wins = sum(1 for r in rs if r > 0)
            wr = wins / len(rs) * 100 if rs else 0
            avg_r = sum(rs) / len(rs) if rs else 0
            shadow = wr < 40 and len(rs) >= 10
            self.db.upsert_scorecard(setup, coin, wr, avg_r, len(rs),
                                     live_weight=1.0 if shadow else 3.0,
                                     shadow=shadow)
    
    def score_confidence(self, setup, coin, base_conf):
        with self.lock:
            card = self.db.get_scorecard(setup, coin)
        if not card:
            return base_conf * 0.85
        wr = card["win_rate"]
        sample = card["sample"]
        weight = card["live_weight"]
        blend = base_conf * 0.5 + wr * 0.5
        if card["shadow"]:
            blend *= 0.5
        trust = min(1.0, sample / 30.0)
        return round(blend * (0.7 + 0.3 * trust) * (weight / 3.0) + 5, 1)
    
    def run_autopsy(self, trade, reason):
        """4-rule loss autopsy."""
        pnl_r = trade.get("pnl_r", 0)
        if pnl_r >= 0:
            return
        entry = trade["entry"]
        orig_sl = trade["orig_sl"]
        risk = abs(entry - orig_sl)
        
        # Rule 1: BE lock tighten
        if trade.get("max_r_reached", 0) >= 0.75 and reason == "sl_hit":
            old = self.params["be_lock_r"]
            new = max(0.5, old - 0.1)
            self.params["be_lock_r"] = new
            self.db.add_lesson(trade["trade_id"], "be_lock_r", old, new,
                               "Reached +0.75R then SL")
        
        # Rule 2: Wick filter tighten
        if trade.get("bars_held", 99) <= 2 and reason == "sl_hit":
            old = self.params["wick_filter"]
            new = min(0.5, old + 0.05)
            self.params["wick_filter"] = new
            self.db.add_lesson(trade["trade_id"], "wick_filter", old, new, "Fast SL")
        
        # Rule 3: Confidence floor raise
        setup, coin = trade.get("setup", "?"), trade["coin"]
        card = self.db.get_scorecard(setup, coin)
        if card and card["win_rate"] < 45 and card["sample"] >= 10:
            old = self.params["confidence_floor"]
            new = min(80, old + 2)
            self.params["confidence_floor"] = new
            self.db.add_lesson(trade["trade_id"], "confidence_floor", old, new, "WR low")
        
        # Rule 4: R:R floor raise
        rr = abs(trade["tp1"] - entry) / max(risk, 1e-9)
        if rr < Config.MIN_RR:
            old = self.params["rr_floor"]
            new = min(2.5, old + 0.05)
            self.params["rr_floor"] = new
            self.db.add_lesson(trade["trade_id"], "rr_floor", old, new, "Low R:R")
        
        self._recalc_iq()
    
    def review_shadow_modes(self):
        for card in self.db.get_all_scorecard():
            wr, sample = card["win_rate"], card["sample"]
            if wr < 40 and sample >= 10 and not card["shadow"]:
                self.db.upsert_scorecard(card["setup"], card["coin"], wr,
                                         card["avg_r"], sample, 1.0, True)
                log.info("Shadow ON: %s/%s", card["setup"], card["coin"])
            elif wr >= 50 and sample >= 15 and card["shadow"]:
                self.db.upsert_scorecard(card["setup"], card["coin"], wr,
                                         card["avg_r"], sample, 3.0, False)
                log.info("Shadow OFF: %s/%s", card["setup"], card["coin"])
    
    def _recalc_iq(self):
        s = self.db.stats_overall()
        if s["total"] < 5:
            self.brain_iq = 50.0
            return
        wr = s["win_rate"]
        avg_r = s["total_r"] / max(s["total"], 1)
        self.brain_iq = round(min(100, max(0, wr * 0.6 + avg_r * 40)), 1)
    
    def status(self):
        cards = self.db.get_all_scorecard()
        return {
            "brain_iq": self.brain_iq,
            "pretrained": self.pretrained,
            "last_pretrain": self.last_pretrain,
            "live_weight": self.live_weight,
            "params": dict(self.params),
            "shadowed_setups": [f"{c['setup']}/{c['coin']}" for c in cards if c["shadow"]],
            "scorecard_count": len(cards),
        }


class BrainScheduler(threading.Thread):
    """Background scheduler — 5m/15m/1h/6h/12h/24h ticks."""
    
    def __init__(self, brain, bot_ref):
        super().__init__(daemon=True, name="BrainScheduler")
        self.brain = brain
        self.bot = bot_ref
        self.last = {"5m": 0, "15m": 0, "1h": 0, "6h": 0, "12h": 0, "24h": 0}
    
    def run(self):
        log.info("Scheduler started")
        while True:
            try:
                t = time.time()
                if t - self.last["5m"] > Config.BRAIN_5MIN_SEC:
                    self.bot["health_check_all"]()
                    self.last["5m"] = t
                if t - self.last["15m"] > Config.BRAIN_15MIN_SEC:
                    self.bot["rescan_zones"]()
                    self.last["15m"] = t
                if t - self.last["1h"] > Config.BRAIN_1HR_SEC:
                    self.brain._recalc_iq()
                    self.last["1h"] = t
                if t - self.last["6h"] > Config.BRAIN_6HR_SEC:
                    self.brain.review_shadow_modes()
                    self.last["6h"] = t
                if t - self.last["12h"] > Config.BRAIN_12HR_SEC:
                    self.last["12h"] = t
                if t - self.last["24h"] > Config.BRAIN_24HR_SEC:
                    self.bot["daily_report"]()
                    self.last["24h"] = t
                time.sleep(20)
            except Exception as e:
                log.error("Scheduler err: %s", e)
