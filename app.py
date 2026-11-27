# =====================================================================
# app.py – SignalBoard Hybrid v2.0 (Self-Learning Adaptive Brain + Zones)
# =====================================================================
import os
import sys
import time
import json
import sqlite3
import logging
import threading
import queue
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import List, Dict, Optional, Tuple
import requests
import pytz
import websocket

try:
    from pymongo import MongoClient
    HAS_PYMONGO = True
except ImportError:
    HAS_PYMONGO = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [SignalBoard-Brain] - %(levelname)s - %(message)s"
)
logger = logging.getLogger("SignalBoard")


# =====================================================================
# 1. CONFIGURATION
# =====================================================================
class Config:
    BOT_NAME = "SignalBoard Hybrid v2.0 (Adaptive Brain)"
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
    RENDER_URL = os.getenv("RENDER_URL", "")
    MONGO_URI = os.getenv("MONGO_URI", "")
    MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "signalboard_brain_db")
    DB_PATH = os.getenv("DB_PATH", "signalboard_brain.db")

    ASSETS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    DISPLAY_NAMES = {
        "BTCUSDT": "BTC/USDT",
        "ETHUSDT": "ETH/USDT",
        "SOLUSDT": "SOL/USDT"
    }

    IST = pytz.timezone("Asia/Kolkata")
    MAX_CANDLES = 350
    COOLDOWN_SECONDS = 1800              # 30 min gap per coin
    MAX_CONCURRENT_TRADES = 3
    DEFAULT_MIN_CONFIDENCE = 65
    BACKTEST_DAYS = int(os.getenv("BACKTEST_DAYS", "30"))
    ROUND_TRIP_FEE_PCT = 0.001           # 0.1% realistic fee + slippage
    RUN_BACKTEST_ON_START = os.getenv("RUN_BACKTEST_ON_START", "true").lower() == "true"

    # Brain Adaptation Settings
    SHADOW_MODE_MIN_WEIGHT = 6.0         # Kam se kam sample weight before blocking
    SHADOW_MODE_WINRATE_CUTOFF = 40.0    # 40% se neeche win rate par Shadow Mode


# =====================================================================
# 2. PERSISTENT BRAIN MEMORY (SQLITE + OPTIONAL MONGODB SYNC)
# =====================================================================
class BrainMemoryDB:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_tables()
        self._init_default_adaptations()

        self.mongo_db = None
        if HAS_PYMONGO and Config.MONGO_URI:
            try:
                client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=5000)
                client.admin.command("ping")
                self.mongo_db = client[Config.MONGO_DB_NAME]
                self._restore_from_mongo_if_empty()
                logger.info("Brain MongoDB cloud backup connected.")
            except Exception as e:
                logger.warning(f"Brain MongoDB unavailable, using local SQLite: {e}")

    def _init_tables(self):
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trade_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT,
                    asset TEXT,
                    setup TEXT,
                    direction TEXT,
                    htf_trend TEXT,
                    confidence INTEGER,
                    pnl_pct REAL,
                    max_favorable_r REAL,
                    candles_held INTEGER,
                    exit_reason TEXT,
                    timestamp INTEGER
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS coin_adaptations (
                    asset TEXT PRIMARY KEY,
                    min_confidence INTEGER,
                    be_trigger_r REAL,
                    trail_trigger_r REAL,
                    wick_min_pct REAL,
                    learned_notes TEXT,
                    updated_at INTEGER
                )
            """)
            self.conn.commit()
            cur.close()

    def _init_default_adaptations(self):
        with self.lock:
            cur = self.conn.cursor()
            for asset in Config.ASSETS:
                cur.execute("""
                    INSERT OR IGNORE INTO coin_adaptations
                    (asset, min_confidence, be_trigger_r, trail_trigger_r, wick_min_pct, learned_notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (asset, Config.DEFAULT_MIN_CONFIDENCE, 1.0, 1.5, 0.40, "Baseline calibrated", int(time.time())))
            self.conn.commit()
            cur.close()

    def _restore_from_mongo_if_empty(self):
        if self.mongo_db is None:
            return
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("SELECT COUNT(*) FROM trade_memory WHERE source='LIVE'")
            live_count = cur.fetchone()[0]
            if live_count == 0:
                docs = list(self.mongo_db.trade_memory.find({}, {"_id": 0}))
                for d in docs:
                    cur.execute("""
                        INSERT INTO trade_memory
                        (source, asset, setup, direction, htf_trend, confidence, pnl_pct, max_favorable_r, candles_held, exit_reason, timestamp)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        d.get("source", "LIVE"), d["asset"], d["setup"], d["direction"],
                        d.get("htf_trend", "NEUTRAL"), d.get("confidence", 70),
                        d["pnl_pct"], d.get("max_favorable_r", 0.0), d.get("candles_held", 1),
                        d.get("exit_reason", ""), d.get("timestamp", int(time.time()))
                    ))
                for ad in self.mongo_db.coin_adaptations.find({}, {"_id": 0}):
                    cur.execute("""
                        INSERT OR REPLACE INTO coin_adaptations
                        (asset, min_confidence, be_trigger_r, trail_trigger_r, wick_min_pct, learned_notes, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        ad["asset"], ad["min_confidence"], ad["be_trigger_r"],
                        ad["trail_trigger_r"], ad["wick_min_pct"], ad.get("learned_notes", ""),
                        ad.get("updated_at", int(time.time()))
                    ))
                self.conn.commit()
                if docs:
                    logger.info(f"Restored {len(docs)} learned memories from MongoDB!")
            cur.close()

    def save_memory(self, record: Dict):
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("""
                INSERT INTO trade_memory
                (source, asset, setup, direction, htf_trend, confidence, pnl_pct, max_favorable_r, candles_held, exit_reason, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record["source"], record["asset"], record["setup"], record["direction"],
                record["htf_trend"], record["confidence"], record["pnl_pct"],
                record["max_favorable_r"], record["candles_held"], record["exit_reason"],
                record["timestamp"]
            ))
            self.conn.commit()
            cur.close()

        if self.mongo_db is not None and record["source"] == "LIVE":
            try:
                self.mongo_db.trade_memory.insert_one(dict(record))
            except Exception:
                pass

    def replace_backtest_memories(self, records: List[Dict]):
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("DELETE FROM trade_memory WHERE source='BACKTEST'")
            for r in records:
                cur.execute("""
                    INSERT INTO trade_memory
                    (source, asset, setup, direction, htf_trend, confidence, pnl_pct, max_favorable_r, candles_held, exit_reason, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    "BACKTEST", r["asset"], r["setup"], r["direction"],
                    r["htf_trend"], r["confidence"], r["pnl_pct"],
                    r["max_favorable_r"], r["candles_held"], r["exit_reason"],
                    r["timestamp"]
                ))
            self.conn.commit()
            cur.close()

    def get_adaptation(self, asset: str) -> Dict:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("""
                SELECT min_confidence, be_trigger_r, trail_trigger_r, wick_min_pct, learned_notes
                FROM coin_adaptations WHERE asset=?
            """, (asset,))
            row = cur.fetchone()
            cur.close()
            if row:
                return {
                    "min_confidence": row[0],
                    "be_trigger_r": row[1],
                    "trail_trigger_r": row[2],
                    "wick_min_pct": row[3],
                    "learned_notes": row[4]
                }
            return {
                "min_confidence": Config.DEFAULT_MIN_CONFIDENCE,
                "be_trigger_r": 1.0,
                "trail_trigger_r": 1.5,
                "wick_min_pct": 0.40,
                "learned_notes": "Default"
            }

    def update_adaptation(self, asset: str, params: Dict):
        now = int(time.time())
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("""
                INSERT OR REPLACE INTO coin_adaptations
                (asset, min_confidence, be_trigger_r, trail_trigger_r, wick_min_pct, learned_notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                asset, params["min_confidence"], params["be_trigger_r"],
                params["trail_trigger_r"], params["wick_min_pct"],
                params["learned_notes"], now
            ))
            self.conn.commit()
            cur.close()

        if self.mongo_db is not None:
            try:
                self.mongo_db.coin_adaptations.update_one(
                    {"asset": asset},
                    {"$set": {**params, "asset": asset, "updated_at": now}},
                    upsert=True
                )
            except Exception:
                pass


# =====================================================================
# 3. SELF-LEARNING ADAPTIVE BRAIN ENGINE
# =====================================================================
class AdaptiveBrain:
    def __init__(self, db: BrainMemoryDB):
        self.db = db

    def pretrain_from_backtest(self, trades: List[Dict]):
        """Seeds the brain with recent 30-day market behavior and calibrates coin rules."""
        records = []
        now = int(time.time())
        for t in trades:
            records.append({
                "source": "BACKTEST",
                "asset": t["asset"],
                "setup": t["setup"],
                "direction": t["direction"],
                "htf_trend": t.get("htf_trend", "NEUTRAL"),
                "confidence": t.get("confidence", 70),
                "pnl_pct": t["pnl_pct"],
                "max_favorable_r": t.get("max_favorable_r", 0.0),
                "candles_held": t.get("candles_held", 1),
                "exit_reason": t.get("result", ""),
                "timestamp": now
            })
        self.db.replace_backtest_memories(records)

        # Auto-calibrate each coin based on historical reversals & fakeouts
        for asset in Config.ASSETS:
            asset_trades = [t for t in trades if t["asset"] == asset]
            if len(asset_trades) < 4:
                continue
            params = self.db.get_adaptation(asset)
            notes = []

            # Check how often trades reached +0.75R before turning into a loss
            premature_reversals = [t for t in asset_trades if t["pnl_pct"] < 0 and t.get("max_favorable_r", 0) >= 0.75]
            if len(premature_reversals) >= 2:
                params["be_trigger_r"] = 0.75
                notes.append("Fast-BE(0.75R)")
            else:
                params["be_trigger_r"] = 1.0

            # Check immediate fakeouts (SL hit within 2 candles)
            quick_losses = [t for t in asset_trades if t["pnl_pct"] < 0 and t.get("candles_held", 5) <= 2]
            if len(quick_losses) / len(asset_trades) > 0.35:
                params["wick_min_pct"] = 0.48
                params["min_confidence"] = 70
                notes.append("StrictWick(48%)")
            else:
                params["wick_min_pct"] = 0.40
                params["min_confidence"] = Config.DEFAULT_MIN_CONFIDENCE

            params["learned_notes"] = ", ".join(notes) if notes else "Optimal baseline"
            self.db.update_adaptation(asset, params)

        logger.info(f"Brain pre-trained with {len(records)} historical patterns.")

    def _get_setup_stats(self, asset: str, setup: str) -> Dict:
        with self.db.lock:
            cur = self.db.conn.cursor()
            cur.execute("""
                SELECT source, pnl_pct FROM trade_memory
                WHERE asset=? AND setup=?
                ORDER BY id DESC LIMIT 60
            """, (asset, setup))
            rows = cur.fetchall()
            cur.close()

        if not rows:
            return {"count": 0, "weight": 0.0, "win_rate": 50.0, "net_pnl": 0.0}

        total_weight = 0.0
        win_weight = 0.0
        weighted_pnl = 0.0
        for source, pnl in rows:
            # LIVE trades carry 3x weight compared to BACKTEST
            w = 3.0 if source == "LIVE" else 1.0
            total_weight += w
            if pnl > 0:
                win_weight += w
            weighted_pnl += pnl * w

        win_rate = (win_weight / total_weight) * 100.0 if total_weight > 0 else 50.0
        return {
            "count": len(rows),
            "weight": round(total_weight, 1),
            "win_rate": round(win_rate, 1),
            "net_pnl": round(weighted_pnl, 2)
        }

    def evaluate_with_brain(self, sig: Dict) -> Dict:
        """
        Applies learned wisdom to a raw candidate signal:
        - Adjusts confidence score up/down based on past performance
        - Flags Shadow Mode if setup has been losing consistently
        """
        asset = sig["asset"]
        setup = sig["setup"]
        params = self.db.get_adaptation(asset)
        stats = self._get_setup_stats(asset, setup)

        adj = 0
        brain_tag = "Learning (New)"
        shadow_mode = False

        if stats["weight"] >= Config.SHADOW_MODE_MIN_WEIGHT:
            wr = stats["win_rate"]
            if wr >= 65.0 and stats["net_pnl"] > 0:
                adj = +8
                brain_tag = f"HOT Setup ({wr}% WR) +8"
            elif wr >= 52.0:
                adj = +3
                brain_tag = f"Proven ({wr}% WR) +3"
            elif wr < Config.SHADOW_MODE_WINRATE_CUTOFF and stats["net_pnl"] < 0:
                adj = -15
                shadow_mode = True
                brain_tag = f"SHADOW MODE ({wr}% WR - Recovering)"
            else:
                adj = -4
                brain_tag = f"Caution ({wr}% WR) -4"

        final_conf = max(30, min(99, sig["confidence"] + adj))
        sig["raw_confidence"] = sig["confidence"]
        sig["confidence"] = final_conf
        sig["brain_tag"] = brain_tag
        sig["shadow_mode"] = shadow_mode
        sig["required_conf"] = params["min_confidence"]
        sig["be_trigger_r"] = params["be_trigger_r"]
        sig["trail_trigger_r"] = params["trail_trigger_r"]
        return sig

    def learn_from_closed_trade(self, trade: Dict, pnl_pct: float, reason: str) -> Optional[str]:
        """Post-Trade Loss Autopsy & Continuous Parameter Adaptation."""
        asset = trade["asset"]
        max_r = trade.get("max_favorable_r", 0.0)
        candles_held = trade.get("candles_held", 1)

        self.db.save_memory({
            "source": "LIVE",
            "asset": asset,
            "setup": trade["setup"],
            "direction": trade["direction"],
            "htf_trend": trade.get("htf_trend", "NEUTRAL"),
            "confidence": trade.get("confidence", 70),
            "pnl_pct": round(pnl_pct, 3),
            "max_favorable_r": round(max_r, 2),
            "candles_held": candles_held,
            "exit_reason": reason,
            "timestamp": int(time.time())
        })

        params = self.db.get_adaptation(asset)
        coin_name = Config.DISPLAY_NAMES.get(asset, asset)
        lesson = None

        if pnl_pct < 0:
            # Autopsy 1: Trade reached +0.75R profit then reversed to SL
            if max_r >= 0.75 and params["be_trigger_r"] > 0.75:
                params["be_trigger_r"] = 0.75
                params["learned_notes"] = "Tightened BE lock to 0.75R after reversal"
                lesson = f"🧠 <b>Brain Lesson ({coin_name}):</b> Trade +{max_r:.2f}R profit se palta — ab Breakeven <b>0.75R</b> par lock hoga."

            # Autopsy 2: Instant fakeout within 2 candles
            elif candles_held <= 2:
                params["wick_min_pct"] = min(0.55, round(params["wick_min_pct"] + 0.04, 2))
                params["min_confidence"] = min(80, params["min_confidence"] + 2)
                params["learned_notes"] = f"Raised wick={int(params['wick_min_pct']*100)}%, minConf={params['min_confidence']}"
                lesson = f"🧠 <b>Brain Lesson ({coin_name}):</b> Jaldi SL hit (Fakeout) — ab Wick filter <b>{int(params['wick_min_pct']*100)}%</b> aur Min Conf <b>{params['min_confidence']}%</b> kar diya gaya."
        else:
            # Reward: Slowly relax overly strict confidence back toward baseline
            if params["min_confidence"] > Config.DEFAULT_MIN_CONFIDENCE:
                params["min_confidence"] -= 1
                params["learned_notes"] = f"Win streak: relaxed minConf to {params['min_confidence']}"
                lesson = f"🧠 <b>Brain Lesson ({coin_name}):</b> Profitable trade ke baad Min Confidence <b>{params['min_confidence']}%</b> par optimize kiya."

        self.db.update_adaptation(asset, params)
        return lesson

    def get_brain_report(self) -> Dict:
        with self.db.lock:
            cur = self.db.conn.cursor()
            cur.execute("SELECT COUNT(*) FROM trade_memory WHERE source='LIVE'")
            live_total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM trade_memory WHERE source='LIVE' AND pnl_pct > 0")
            live_wins = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM trade_memory WHERE source='BACKTEST'")
            bt_total = cur.fetchone()[0]
            cur.close()

        setups_matrix = {}
        for asset in Config.ASSETS:
            setups_matrix[asset] = {
                "adapted_rules": self.db.get_adaptation(asset),
                "GREEN_ZONE_BUY": self._get_setup_stats(asset, "GREEN ZONE BUY"),
                "RED_ZONE_SELL": self._get_setup_stats(asset, "RED ZONE SELL"),
                "SQUEEZE_BUY": self._get_setup_stats(asset, "SQUEEZE BREAKOUT BUY"),
                "SQUEEZE_SELL": self._get_setup_stats(asset, "SQUEEZE BREAKOUT SELL"),
            }

        iq_score = min(100, 50 + bt_total // 3 + live_total * 3)
        return {
            "brain_iq": iq_score,
            "live_trades_learned": live_total,
            "live_win_rate_pct": round((live_wins / live_total) * 100, 1) if live_total > 0 else 0.0,
            "backtest_patterns_learned": bt_total,
            "cloud_backup": self.db.mongo_db is not None,
            "coin_intelligence": setups_matrix
        }

    def format_telegram_brain(self) -> str:
        rep = self.get_brain_report()
        lines = [
            f"🧠 <b>SIGNALBOARD ADAPTIVE BRAIN STATUS</b>",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"🎓 Brain IQ Level: <b>{rep['brain_iq']}/100</b>",
            f"📚 Memories: <b>{rep['backtest_patterns_learned']}</b> Backtest + <b>{rep['live_trades_learned']}</b> Live Trades",
            f"🏆 Live Accuracy: <b>{rep['live_win_rate_pct']}%</b> | Cloud Sync: {'✅' if rep['cloud_backup'] else '💾 Local'}",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        ]
        for asset in Config.ASSETS:
            name = Config.DISPLAY_NAMES.get(asset, asset)
            info = rep["coin_intelligence"][asset]
            rules = info["adapted_rules"]
            lines.append(
                f"🪙 <b>{name}</b> | MinConf: {rules['min_confidence']}% | BE: {rules['be_trigger_r']}R | Wick: {int(rules['wick_min_pct']*100)}%"
            )
            for label, key in [("Green Buy", "GREEN_ZONE_BUY"), ("Red Sell", "RED_ZONE_SELL"), ("Squeeze Buy", "SQUEEZE_BUY"), ("Squeeze Sell", "SQUEEZE_SELL")]:
                st = info[key]
                if st["count"] > 0:
                    status_icon = "❄️ SHADOW" if (st["weight"] >= Config.SHADOW_MODE_MIN_WEIGHT and st["win_rate"] < Config.SHADOW_MODE_WINRATE_CUTOFF and st["net_pnl"] < 0) else ("🔥 HOT" if st["win_rate"] >= 62 else "✅")
                    lines.append(f"   • {label}: {st['win_rate']}% WR ({st['count']} trades) {status_icon}")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        return "\n".join(lines)


# =====================================================================
# 4. TECHNICAL INDICATORS & RED/GREEN ZONE ENGINE
# =====================================================================
class TechnicalTools:
    @staticmethod
    def ema(values: List[float], period: int) -> List[float]:
        if len(values) < period:
            return []
        result = [sum(values[:period]) / period]
        k = 2.0 / (period + 1)
        for val in values[period:]:
            result.append((val - result[-1]) * k + result[-1])
        return result

    @staticmethod
    def rsi(closes: List[float], period: int = 14) -> float:
        if len(closes) < period + 1:
            return 50.0
        deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(d, 0.0) for d in deltas[:period]]
        losses = [max(-d, 0.0) for d in deltas[:period]]
        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period

        for d in deltas[period:]:
            avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
            avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period

        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100.0 - (100.0 / (1.0 + rs))

    @staticmethod
    def atr(candles: List[Dict], period: int = 14) -> float:
        if len(candles) < period + 1:
            return 0.0
        trs = []
        for i in range(1, len(candles)):
            h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr_val = sum(trs[:period]) / period
        for tr in trs[period:]:
            atr_val = (atr_val * (period - 1) + tr) / period
        return atr_val


class ZoneEngine:
    @staticmethod
    def detect_zones(candles: List[Dict], atr: float) -> Tuple[List[Dict], List[Dict]]:
        if len(candles) < 25 or atr <= 0:
            return [], []

        vols = [c["volume"] for c in candles[-25:-1]]
        vol_ma = sum(vols) / max(1, len(vols))
        current_price = candles[-1]["close"]

        raw_green, raw_red = [], []
        start_idx = max(2, len(candles) - 80)

        for i in range(start_idx, len(candles) - 1):
            base = candles[i - 1]
            impulse = candles[i]
            body = impulse["close"] - impulse["open"]

            if body > 1.3 * atr and impulse["volume"] > 1.15 * vol_ma:
                z_low = base["low"]
                z_high = max(base["high"], z_low + 0.4 * atr)
                if not any(candles[j]["close"] < z_low for j in range(i + 1, len(candles))):
                    raw_green.append({"low": z_low, "high": z_high, "strength": round(body / atr, 2), "source": "Impulse Demand"})

            elif -body > 1.3 * atr and impulse["volume"] > 1.15 * vol_ma:
                z_high = base["high"]
                z_low = min(base["low"], z_high - 0.4 * atr)
                if not any(candles[j]["close"] > z_high for j in range(i + 1, len(candles))):
                    raw_red.append({"low": z_low, "high": z_high, "strength": round(abs(body) / atr, 2), "source": "Impulse Supply"})

        for i in range(start_idx, len(candles) - 2):
            c = candles[i]
            if (c["low"] < candles[i - 1]["low"] and c["low"] < candles[i - 2]["low"] and
                    c["low"] < candles[i + 1]["low"] and c["low"] < candles[i + 2]["low"]):
                z_low = c["low"]
                z_high = z_low + 0.45 * atr
                if not any(candles[j]["close"] < z_low for j in range(i + 2, len(candles))):
                    raw_green.append({"low": z_low, "high": z_high, "strength": 1.2, "source": "Swing Support"})

            if (c["high"] > candles[i - 1]["high"] and c["high"] > candles[i - 2]["high"] and
                    c["high"] > candles[i + 1]["high"] and c["high"] > candles[i + 2]["high"]):
                z_high = c["high"]
                z_low = z_high - 0.45 * atr
                if not any(candles[j]["close"] > z_high for j in range(i + 2, len(candles))):
                    raw_red.append({"low": z_low, "high": z_high, "strength": 1.2, "source": "Swing Resistance"})

        green_zones = ZoneEngine._cluster_zones([z for z in raw_green if z["low"] <= current_price * 1.005], is_green=True)
        red_zones = ZoneEngine._cluster_zones([z for z in raw_red if z["high"] >= current_price * 0.995], is_green=False)
        return green_zones[:3], red_zones[:3]

    @staticmethod
    def _cluster_zones(zones: List[Dict], is_green: bool) -> List[Dict]:
        if not zones:
            return []
        zones.sort(key=lambda x: x["high"] if is_green else x["low"], reverse=is_green)
        merged = []
        for z in zones:
            if not merged:
                merged.append(z)
                continue
            prev = merged[-1]
            mid_prev = (prev["low"] + prev["high"]) / 2.0
            mid_curr = (z["low"] + z["high"]) / 2.0
            if abs(mid_prev - mid_curr) / max(mid_prev, 1e-9) < 0.004:
                prev["low"] = min(prev["low"], z["low"])
                prev["high"] = max(prev["high"], z["high"])
                prev["strength"] = round(max(prev["strength"], z["strength"]) + 0.3, 2)
                prev["source"] = "Confluence Zone"
            else:
                merged.append(z)
        return merged


# =====================================================================
# 5. HYBRID SIGNAL ENGINE (CONTROLLED BY LEARNED PARAMETERS)
# =====================================================================
class HybridSignalEngine:
    @staticmethod
    def evaluate(asset: str, candles_15m: List[Dict], candles_1h: List[Dict], wick_min_pct: float = 0.40) -> Optional[Dict]:
        if len(candles_15m) < 40 or len(candles_1h) < 55:
            return None

        atr_15 = TechnicalTools.atr(candles_15m, 14)
        if atr_15 <= 0:
            return None

        last = candles_15m[-1]
        prev = candles_15m[-2]
        price = last["close"]
        candle_range = last["high"] - last["low"]
        if candle_range <= 0:
            return None

        closes_15 = [c["close"] for c in candles_15m[-40:]]
        rsi_15 = TechnicalTools.rsi(closes_15, 14)

        vols_15 = [c["volume"] for c in candles_15m[-21:-1]]
        vol_ma = sum(vols_15) / max(1, len(vols_15))
        vol_ratio = last["volume"] / max(vol_ma, 1e-9)

        closes_1h = [c["close"] for c in candles_1h[-60:]]
        ema20_1h = TechnicalTools.ema(closes_1h, 20)
        ema50_1h = TechnicalTools.ema(closes_1h, 50)
        if not ema20_1h or not ema50_1h:
            return None
        htf_trend = "BULLISH" if ema20_1h[-1] > ema50_1h[-1] else "BEARISH"

        green_zones, red_zones = ZoneEngine.detect_zones(candles_15m, atr_15)
        nearest_green = green_zones[0] if green_zones else None
        nearest_red = red_zones[0] if red_zones else None

        lower_wick = min(last["open"], last["close"]) - last["low"]
        upper_wick = last["high"] - max(last["open"], last["close"])
        lower_wick_pct = lower_wick / candle_range
        upper_wick_pct = upper_wick / candle_range

        # SETUP A: GREEN ZONE BUY
        if nearest_green:
            touched_green = (last["low"] <= nearest_green["high"] * 1.001) and (price >= nearest_green["low"] * 0.997)
            bullish_reject = (lower_wick_pct >= wick_min_pct and price >= last["open"]) or (
                price > prev["high"] and price > last["open"]
            )
            if touched_green and bullish_reject and rsi_15 < 62 and vol_ratio >= 0.95:
                sl = min(nearest_green["low"], last["low"]) - 0.5 * atr_15
                risk = price - sl
                if risk > 0:
                    tp = nearest_red["low"] if (nearest_red and (nearest_red["low"] - price) >= 2.0 * risk) else (price + 2.2 * risk)
                    rr = (tp - price) / risk
                    conf = min(95, int(68 + (lower_wick_pct * 20) + (5 if htf_trend == "BULLISH" else 0) + min(10, vol_ratio * 4)))
                    return {
                        "asset": asset, "direction": "BUY", "setup": "GREEN ZONE BUY",
                        "entry": price, "sl": sl, "tp": tp, "rr": round(rr, 2),
                        "confidence": conf, "htf_trend": htf_trend,
                        "rsi": round(rsi_15, 1), "vol_ratio": round(vol_ratio, 2),
                        "green_zone": nearest_green, "red_zone": nearest_red,
                        "reason": f"Green Zone Bounce ({nearest_green['source']}) + Wick {int(lower_wick_pct*100)}% + Vol {vol_ratio:.1f}x"
                    }

        # SETUP B: RED ZONE SELL
        if nearest_red:
            touched_red = (last["high"] >= nearest_red["low"] * 0.999) and (price <= nearest_red["high"] * 1.003)
            bearish_reject = (upper_wick_pct >= wick_min_pct and price <= last["open"]) or (
                price < prev["low"] and price < last["open"]
            )
            if touched_red and bearish_reject and rsi_15 > 38 and vol_ratio >= 0.95:
                sl = max(nearest_red["high"], last["high"]) + 0.5 * atr_15
                risk = sl - price
                if risk > 0:
                    tp = nearest_green["high"] if (nearest_green and (price - nearest_green["high"]) >= 2.0 * risk) else (price - 2.2 * risk)
                    rr = (price - tp) / risk
                    conf = min(95, int(68 + (upper_wick_pct * 20) + (5 if htf_trend == "BEARISH" else 0) + min(10, vol_ratio * 4)))
                    return {
                        "asset": asset, "direction": "SELL", "setup": "RED ZONE SELL",
                        "entry": price, "sl": sl, "tp": tp, "rr": round(rr, 2),
                        "confidence": conf, "htf_trend": htf_trend,
                        "rsi": round(rsi_15, 1), "vol_ratio": round(vol_ratio, 2),
                        "green_zone": nearest_green, "red_zone": nearest_red,
                        "reason": f"Red Zone Rejection ({nearest_red['source']}) + Wick {int(upper_wick_pct*100)}% + Vol {vol_ratio:.1f}x"
                    }

        # SETUP C: SQUEEZE BREAKOUT
        box_candles = candles_15m[-8:-1]
        box_high = max(c["high"] for c in box_candles)
        box_low = min(c["low"] for c in box_candles)
        is_squeezed = (box_high - box_low) < (2.4 * atr_15)

        if is_squeezed and vol_ratio >= 1.45:
            if htf_trend == "BULLISH" and price > box_high and 48 <= rsi_15 <= 68:
                sl = price - 1.3 * atr_15
                tp = price + 2.6 * atr_15
                conf = min(94, int(66 + min(15, vol_ratio * 6)))
                return {
                    "asset": asset, "direction": "BUY", "setup": "SQUEEZE BREAKOUT BUY",
                    "entry": price, "sl": sl, "tp": tp, "rr": 2.0,
                    "confidence": conf, "htf_trend": htf_trend,
                    "rsi": round(rsi_15, 1), "vol_ratio": round(vol_ratio, 2),
                    "green_zone": nearest_green, "red_zone": nearest_red,
                    "reason": f"Range Squeeze Breakout + 1H Bullish + Vol {vol_ratio:.1f}x"
                }
            if htf_trend == "BEARISH" and price < box_low and 32 <= rsi_15 <= 52:
                sl = price + 1.3 * atr_15
                tp = price - 2.6 * atr_15
                conf = min(94, int(66 + min(15, vol_ratio * 6)))
                return {
                    "asset": asset, "direction": "SELL", "setup": "SQUEEZE BREAKOUT SELL",
                    "entry": price, "sl": sl, "tp": tp, "rr": 2.0,
                    "confidence": conf, "htf_trend": htf_trend,
                    "rsi": round(rsi_15, 1), "vol_ratio": round(vol_ratio, 2),
                    "green_zone": nearest_green, "red_zone": nearest_red,
                    "reason": f"Range Squeeze Breakdown + 1H Bearish + Vol {vol_ratio:.1f}x"
                }

        return None


# =====================================================================
# 6. BINANCE HISTORICAL DATA FETCHER
# =====================================================================
def fetch_binance_klines(symbol: str, interval: str, days: int) -> List[Dict]:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (days * 86400 * 1000)
    all_candles = []
    current_start = start_ms

    while current_start < end_ms:
        try:
            resp = requests.get(
                "https://api.binance.com/api/v3/klines",
                params={"symbol": symbol, "interval": interval, "startTime": current_start, "endTime": end_ms, "limit": 1000},
                timeout=15
            )
            if resp.status_code != 200:
                break
            data = resp.json()
            if not data:
                break
            for d in data:
                all_candles.append({
                    "timestamp": int(d[0] // 1000),
                    "open": float(d[1]), "high": float(d[2]),
                    "low": float(d[3]), "close": float(d[4]),
                    "volume": float(d[5]), "complete": True
                })
            last_open_ms = int(data[-1][0])
            if last_open_ms <= current_start:
                break
            current_start = last_open_ms + 1
            time.sleep(0.15)
        except Exception as e:
            logger.error(f"Kline fetch error for {symbol} ({interval}): {e}")
            break

    return all_candles


# =====================================================================
# 7. BACKTEST & BRAIN PRE-TRAINER ENGINE
# =====================================================================
class BacktestEngine:
    @staticmethod
    def run(days: int = 30, brain: Optional[AdaptiveBrain] = None) -> Dict:
        logger.info(f"Running {days}-day backtest & brain pre-training...")
        summary = {
            "days": days,
            "generated_at": datetime.now(Config.IST).strftime("%Y-%m-%d %H:%M IST"),
            "assets": {},
            "overall": {}
        }
        all_trades = []

        for asset in Config.ASSETS:
            candles_15m = fetch_binance_klines(asset, "15m", days + 3)
            candles_1h = fetch_binance_klines(asset, "1h", days + 5)

            if len(candles_15m) < 100 or len(candles_1h) < 60:
                summary["assets"][asset] = {"error": "Insufficient data"}
                continue

            active_trade = None
            last_signal_idx = -10
            asset_trades = []

            for i in range(80, len(candles_15m)):
                c = candles_15m[i]

                if active_trade:
                    active_trade["candles_held"] += 1
                    entry = active_trade["entry"]
                    sl = active_trade["sl"]
                    tp = active_trade["tp"]
                    risk = abs(entry - active_trade["initial_sl"])

                    if active_trade["direction"] == "BUY":
                        fav_r = (c["high"] - entry) / max(risk, 1e-9)
                        active_trade["max_favorable_r"] = max(active_trade["max_favorable_r"], fav_r)

                        if c["low"] <= sl:
                            net_ret = ((sl - entry) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                            asset_trades.append({**active_trade, "exit": sl, "pnl_pct": net_ret, "result": "WIN" if net_ret > 0 else "LOSS"})
                            active_trade = None
                        elif c["high"] >= tp:
                            net_ret = ((tp - entry) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                            asset_trades.append({**active_trade, "exit": tp, "pnl_pct": net_ret, "result": "WIN"})
                            active_trade = None
                        else:
                            if not active_trade["be"] and c["high"] >= entry + risk:
                                active_trade["sl"] = entry
                                active_trade["be"] = True
                            if not active_trade["trail"] and c["high"] >= entry + 1.5 * risk:
                                active_trade["sl"] = entry + 0.75 * risk
                                active_trade["trail"] = True

                    else:  # SELL
                        fav_r = (entry - c["low"]) / max(risk, 1e-9)
                        active_trade["max_favorable_r"] = max(active_trade["max_favorable_r"], fav_r)

                        if c["high"] >= sl:
                            net_ret = ((entry - sl) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                            asset_trades.append({**active_trade, "exit": sl, "pnl_pct": net_ret, "result": "WIN" if net_ret > 0 else "LOSS"})
                            active_trade = None
                        elif c["low"] <= tp:
                            net_ret = ((entry - tp) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                            asset_trades.append({**active_trade, "exit": tp, "pnl_pct": net_ret, "result": "WIN"})
                            active_trade = None
                        else:
                            if not active_trade["be"] and c["low"] <= entry - risk:
                                active_trade["sl"] = entry
                                active_trade["be"] = True
                            if not active_trade["trail"] and c["low"] <= entry - 1.5 * risk:
                                active_trade["sl"] = entry - 0.75 * risk
                                active_trade["trail"] = True

                if not active_trade and (i - last_signal_idx) >= 4:
                    win_15 = candles_15m[max(0, i - 250): i + 1]
                    cutoff_ts = c["timestamp"] + 900
                    win_1h = [h for h in candles_1h if (h["timestamp"] + 3600) <= cutoff_ts][-120:]

                    sig = HybridSignalEngine.evaluate(asset, win_15, win_1h)
                    if sig and sig["confidence"] >= Config.DEFAULT_MIN_CONFIDENCE:
                        active_trade = {
                            "asset": asset,
                            "direction": sig["direction"],
                            "setup": sig["setup"],
                            "htf_trend": sig["htf_trend"],
                            "confidence": sig["confidence"],
                            "entry": sig["entry"],
                            "initial_sl": sig["sl"],
                            "sl": sig["sl"],
                            "tp": sig["tp"],
                            "be": False,
                            "trail": False,
                            "max_favorable_r": 0.0,
                            "candles_held": 0
                        }
                        last_signal_idx = i

            summary["assets"][asset] = BacktestEngine._calc_metrics(asset_trades)
            all_trades.extend(asset_trades)

        summary["overall"] = BacktestEngine._calc_metrics(all_trades)
        if brain and all_trades:
            brain.pretrain_from_backtest(all_trades)
            summary["brain_pretrained_count"] = len(all_trades)

        return summary

    @staticmethod
    def _calc_metrics(trades: List[Dict]) -> Dict:
        total = len(trades)
        if total == 0:
            return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0, "profit_factor": 0.0, "net_pnl_pct": 0.0, "max_drawdown_pct": 0.0}
        wins = [t for t in trades if t["pnl_pct"] > 0]
        losses = [t for t in trades if t["pnl_pct"] <= 0]
        gross_win = sum(t["pnl_pct"] for t in wins)
        gross_loss = abs(sum(t["pnl_pct"] for t in losses))
        net_pnl = sum(t["pnl_pct"] for t in trades)

        equity, peak, max_dd = 0.0, 0.0, 0.0
        for t in trades:
            equity += t["pnl_pct"]
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)

        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else round(gross_win, 2)
        return {
            "trades": total, "wins": len(wins), "losses": len(losses),
            "win_rate_pct": round((len(wins) / total) * 100, 1),
            "profit_factor": pf, "net_pnl_pct": round(net_pnl, 2),
            "max_drawdown_pct": round(max_dd, 2)
        }

    @staticmethod
    def format_telegram_report(report: Dict) -> str:
        ov = report.get("overall", {})
        lines = [
            f"📊 <b>SIGNALBOARD {report['days']}-DAY BACKTEST + BRAIN TRAIN</b>",
            f"🕒 {report['generated_at']}",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"• Total Trades: <b>{ov.get('trades', 0)}</b> (W: {ov.get('wins', 0)} | L: {ov.get('losses', 0)})",
            f"• Win Rate: <b>{ov.get('win_rate_pct', 0)}%</b> | PF: <b>{ov.get('profit_factor', 0)}</b>",
            f"• Net Return: <b>{ov.get('net_pnl_pct', 0):+.2f}%</b> | Max DD: <b>-{ov.get('max_drawdown_pct', 0):.2f}%</b>",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        ]
        for asset, m in report.get("assets", {}).items():
            name = Config.DISPLAY_NAMES.get(asset, asset)
            if "error" not in m:
                lines.append(f"• <b>{name}</b>: {m['trades']} trades | WR: {m['win_rate_pct']}% | PnL: {m['net_pnl_pct']:+.2f}%")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        return "\n".join(lines)


# =====================================================================
# 8. TELEGRAM SENDER
# =====================================================================
class TelegramSender:
    def __init__(self):
        self.token = Config.TELEGRAM_BOT_TOKEN
        self.chat_id = Config.TELEGRAM_CHAT_ID
        self.q = queue.Queue()
        self.session = requests.Session()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while True:
            text = self.q.get()
            if not self.token or not self.chat_id:
                logger.info(f"[TELEGRAM PREVIEW]\n{text}")
                continue
            for attempt in range(3):
                try:
                    resp = self.session.post(
                        f"https://api.telegram.org/bot{self.token}/sendMessage",
                        data={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"},
                        timeout=10
                    )
                    if resp.status_code == 200:
                        break
                except Exception:
                    time.sleep(2 * (attempt + 1))

    def send(self, text: str):
        self.q.put(text)

    def send_signal(self, sig: Dict, trade_id: str):
        coin = Config.DISPLAY_NAMES.get(sig["asset"], sig["asset"])
        icon = "🟢 BUY" if sig["direction"] == "BUY" else "🔴 SELL"
        rz = sig.get("red_zone")
        gz = sig.get("green_zone")

        red_str = f"{rz['low']:.2f} — {rz['high']:.2f}" if rz else "Not nearby"
        green_str = f"{gz['low']:.2f} — {gz['high']:.2f}" if gz else "Not nearby"

        msg = (
            f"⚡ <b>SIGNALBOARD | {icon}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🪙 Pair: <b>{coin}</b> | 🆔 <code>{trade_id}</code>\n"
            f"🎯 Setup: <b>{sig['setup']}</b>\n"
            f"🧠 Brain: <b>{sig['brain_tag']}</b>\n"
            f"🔥 Confidence: <b>{sig['confidence']}%</b> | ⚖️ R:R <b>1:{sig['rr']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Entry: <b>{sig['entry']:.2f}</b>\n"
            f"🛑 Stop Loss: <b>{sig['sl']:.2f}</b> (BE @ +{sig['be_trigger_r']}R)\n"
            f"🎯 Take Profit: <b>{sig['tp']:.2f}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🟥 <b>RED ZONE (Sell):</b> {red_str}\n"
            f"📍 <b>CURRENT PRICE:</b> {sig['entry']:.2f}\n"
            f"🟩 <b>GREEN ZONE (Buy):</b> {green_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 <b>Logic:</b> {sig['reason']}"
        )
        self.send(msg)


# =====================================================================
# 9. LIVE SIGNALBOARD ORCHESTRATOR (WITH SHADOW & LIVE TRACKING)
# =====================================================================
class SignalBoardBot:
    def __init__(self):
        self.candles = {"15m": {a: [] for a in Config.ASSETS}, "1h": {a: [] for a in Config.ASSETS}}
        self.latest_price = {a: 0.0 for a in Config.ASSETS}
        self.active_trades = {}      # Live signals sent to Telegram
        self.shadow_trades = {}      # Paper-tracked weak setups for Brain recovery
        self.last_signal_time = {a: 0.0 for a in Config.ASSETS}
        self.lock = threading.Lock()
        self.telegram = TelegramSender()
        self.brain_db = BrainMemoryDB(Config.DB_PATH)
        self.brain = AdaptiveBrain(self.brain_db)
        self.last_backtest_report = None
        self.start_time = time.time()
        self.trade_counter = 0

    def bootstrap_history(self):
        logger.info("Loading initial 15m & 1h candles from Binance...")
        for asset in Config.ASSETS:
            c15 = fetch_binance_klines(asset, "15m", 4)
            c1h = fetch_binance_klines(asset, "1h", 7)
            if c15:
                self.candles["15m"][asset] = c15[-Config.MAX_CANDLES:]
                self.latest_price[asset] = c15[-1]["close"]
            if c1h:
                self.candles["1h"][asset] = c1h[-Config.MAX_CANDLES:]

    def on_kline_message(self, symbol: str, interval: str, kline: Dict):
        price = float(kline["c"])
        self.latest_price[symbol] = price

        if interval == "15m":
            self._manage_trades(symbol, price, is_shadow=False)
            self._manage_trades(symbol, price, is_shadow=True)

        is_closed = bool(kline["x"])
        candle_obj = {
            "timestamp": int(kline["t"] // 1000),
            "open": float(kline["o"]), "high": float(kline["h"]),
            "low": float(kline["l"]), "close": price,
            "volume": float(kline["v"]), "complete": is_closed
        }

        if not is_closed:
            return

        with self.lock:
            store = self.candles[interval][symbol]
            if store and store[-1]["timestamp"] == candle_obj["timestamp"]:
                store[-1] = candle_obj
            else:
                store.append(candle_obj)
                if len(store) > Config.MAX_CANDLES:
                    store.pop(0)

            if interval == "15m":
                if symbol in self.active_trades:
                    self.active_trades[symbol]["candles_held"] += 1
                if symbol in self.shadow_trades:
                    self.shadow_trades[symbol]["candles_held"] += 1
                self._check_for_signal(symbol)

    def _check_for_signal(self, asset: str):
        if asset in self.active_trades or asset in self.shadow_trades:
            return
        if len(self.active_trades) >= Config.MAX_CONCURRENT_TRADES:
            return
        if time.time() - self.last_signal_time[asset] < Config.COOLDOWN_SECONDS:
            return

        adapted = self.brain_db.get_adaptation(asset)
        raw_sig = HybridSignalEngine.evaluate(
            asset,
            self.candles["15m"][asset],
            self.candles["1h"][asset],
            wick_min_pct=adapted["wick_min_pct"]
        )
        if not raw_sig:
            return

        sig = self.brain.evaluate_with_brain(raw_sig)
        if sig["confidence"] < sig["required_conf"] and not sig["shadow_mode"]:
            return

        self.trade_counter += 1
        trade_obj = {
            "id": f"SB-{asset.replace('USDT', '')}-{self.trade_counter:03d}",
            "asset": asset,
            "direction": sig["direction"],
            "setup": sig["setup"],
            "htf_trend": sig["htf_trend"],
            "confidence": sig["confidence"],
            "entry": sig["entry"],
            "initial_sl": sig["sl"],
            "sl": sig["sl"],
            "tp": sig["tp"],
            "be_trigger_r": sig["be_trigger_r"],
            "trail_trigger_r": sig["trail_trigger_r"],
            "be_locked": False,
            "trail_locked": False,
            "max_favorable_r": 0.0,
            "candles_held": 0
        }

        if sig["shadow_mode"]:
            self.shadow_trades[asset] = trade_obj
            logger.info(f"Shadow Trade Started (Brain Testing): {trade_obj['id']} {sig['setup']}")
            return

        self.active_trades[asset] = trade_obj
        self.last_signal_time[asset] = time.time()
        self.telegram.send_signal(sig, trade_obj["id"])

    def _manage_trades(self, asset: str, price: float, is_shadow: bool):
        with self.lock:
            pool = self.shadow_trades if is_shadow else self.active_trades
            trade = pool.get(asset)
            if not trade:
                return

            entry = trade["entry"]
            tp = trade["tp"]
            risk = abs(entry - trade["initial_sl"])
            coin = Config.DISPLAY_NAMES.get(asset, asset)
            be_r = trade["be_trigger_r"]
            tr_r = trade["trail_trigger_r"]

            if trade["direction"] == "BUY":
                curr_r = (price - entry) / max(risk, 1e-9)
                trade["max_favorable_r"] = max(trade["max_favorable_r"], curr_r)

                if not trade["be_locked"] and price >= entry + be_r * risk:
                    trade["sl"] = entry
                    trade["be_locked"] = True
                    if not is_shadow:
                        self.telegram.send(f"🛡️ <b>{trade['id']} ({coin})</b>: +{be_r}R reached! SL locked at Breakeven ({entry:.2f}).")
                elif not trade["trail_locked"] and price >= entry + tr_r * risk:
                    new_sl = entry + 0.75 * risk
                    trade["sl"] = new_sl
                    trade["trail_locked"] = True
                    if not is_shadow:
                        self.telegram.send(f"📈 <b>{trade['id']} ({coin})</b>: +{tr_r}R reached! Trailing SL locked at {new_sl:.2f}.")

                closed_reason = None
                exit_px = price
                if price <= trade["sl"]:
                    closed_reason = "SL Hit"
                    exit_px = trade["sl"]
                elif price >= tp:
                    closed_reason = "TP Hit"
                    exit_px = tp

                if closed_reason:
                    pnl_pct = ((exit_px - entry) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                    lesson = self.brain.learn_from_closed_trade(trade, pnl_pct, closed_reason)
                    if not is_shadow:
                        tag = "🎯 TARGET HIT" if pnl_pct > 0 else "🔒 CLOSED"
                        self.telegram.send(f"{tag} <b>{trade['id']} ({coin})</b> | {closed_reason} @ {exit_px:.2f} | Net: <b>{pnl_pct:+.2f}%</b>")
                        if lesson:
                            self.telegram.send(lesson)
                    del pool[asset]

            else:  # SELL
                curr_r = (entry - price) / max(risk, 1e-9)
                trade["max_favorable_r"] = max(trade["max_favorable_r"], curr_r)

                if not trade["be_locked"] and price <= entry - be_r * risk:
                    trade["sl"] = entry
                    trade["be_locked"] = True
                    if not is_shadow:
                        self.telegram.send(f"🛡️ <b>{trade['id']} ({coin})</b>: +{be_r}R reached! SL locked at Breakeven ({entry:.2f}).")
                elif not trade["trail_locked"] and price <= entry - tr_r * risk:
                    new_sl = entry - 0.75 * risk
                    trade["sl"] = new_sl
                    trade["trail_locked"] = True
                    if not is_shadow:
                        self.telegram.send(f"📉 <b>{trade['id']} ({coin})</b>: +{tr_r}R reached! Trailing SL locked at {new_sl:.2f}.")

                closed_reason = None
                exit_px = price
                if price >= trade["sl"]:
                    closed_reason = "SL Hit"
                    exit_px = trade["sl"]
                elif price <= tp:
                    closed_reason = "TP Hit"
                    exit_px = tp

                if closed_reason:
                    pnl_pct = ((entry - exit_px) / entry - Config.ROUND_TRIP_FEE_PCT) * 100
                    lesson = self.brain.learn_from_closed_trade(trade, pnl_pct, closed_reason)
                    if not is_shadow:
                        tag = "🎯 TARGET HIT" if pnl_pct > 0 else "🔒 CLOSED"
                        self.telegram.send(f"{tag} <b>{trade['id']} ({coin})</b> | {closed_reason} @ {exit_px:.2f} | Net: <b>{pnl_pct:+.2f}%</b>")
                        if lesson:
                            self.telegram.send(lesson)
                    del pool[asset]

    def start_websocket(self):
        streams = [f"{a.lower()}@kline_{tf}" for a in Config.ASSETS for tf in ("15m", "1h")]
        url = f"wss://stream.binance.com:9443/stream?streams={'/'.join(streams)}"

        def _loop():
            while True:
                try:
                    ws = websocket.WebSocketApp(
                        url,
                        on_message=lambda w, m: self._handle_ws_raw(m),
                        on_error=lambda w, e: None,
                        on_close=lambda w, c, msg: logger.warning("WS reconnecting...")
                    )
                    ws.run_forever(ping_interval=25, ping_timeout=10)
                except Exception:
                    pass
                time.sleep(5)

        threading.Thread(target=_loop, daemon=True).start()

    def _handle_ws_raw(self, raw_msg: str):
        try:
            k = json.loads(raw_msg).get("data", {}).get("k")
            if k and k.get("s") in Config.ASSETS:
                self.on_kline_message(k["s"], k["i"], k)
        except Exception:
            pass

    def _self_ping(self):
        while True:
            time.sleep(300)
            if Config.RENDER_URL:
                try:
                    requests.get(Config.RENDER_URL, timeout=10)
                except Exception:
                    pass


# =====================================================================
# 10. HTTP SERVER (/ , /backtest , /brain)
# =====================================================================
def start_http_server(bot: SignalBoardBot):
    port = int(os.environ.get("PORT", 10000))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path_only = self.path.split("?")[0]
            query = self.path.split("?")[1] if "?" in self.path else ""

            if path_only == "/brain":
                rep = bot.brain.get_brain_report()
                if "send=1" in query:
                    bot.telegram.send(bot.brain.format_telegram_brain())
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(rep, indent=2).encode())
                return

            if path_only == "/backtest":
                days = Config.BACKTEST_DAYS
                for part in query.split("&"):
                    if part.startswith("days="):
                        try:
                            days = max(3, min(90, int(part.split("=")[1])))
                        except ValueError:
                            pass
                report = BacktestEngine.run(days=days, brain=bot.brain)
                bot.last_backtest_report = report
                if "send=1" in query:
                    bot.telegram.send(BacktestEngine.format_telegram_report(report))
                    bot.telegram.send(bot.brain.format_telegram_brain())
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(report, indent=2).encode())
                return

            zones_view = {}
            for a in Config.ASSETS:
                c15 = bot.candles["15m"][a]
                atr = TechnicalTools.atr(c15, 14) if len(c15) > 20 else 0
                gz, rz = ZoneEngine.detect_zones(c15, atr)
                zones_view[a] = {
                    "price": bot.latest_price[a],
                    "red_zone": rz[0] if rz else None,
                    "green_zone": gz[0] if gz else None,
                    "learned_rules": bot.brain_db.get_adaptation(a)
                }

            status_data = {
                "bot": Config.BOT_NAME,
                "status": "online",
                "uptime_sec": int(time.time() - bot.start_time),
                "active_live_trades": bot.active_trades,
                "shadow_paper_trades": bot.shadow_trades,
                "live_zones_and_rules": zones_view
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(status_data, indent=2).encode())

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("0.0.0.0", port), Handler)
    logger.info(f"SignalBoard Brain Server active on port {port}")
    server.serve_forever()


# =====================================================================
# 11. ENTRY POINT
# =====================================================================
if __name__ == "__main__":
    bot = SignalBoardBot()
    threading.Thread(target=start_http_server, args=(bot,), daemon=True).start()
    bot.bootstrap_history()
    bot.start_websocket()
    threading.Thread(target=bot._self_ping, daemon=True).start()

    bot.telegram.send(f"🚀 <b>{Config.BOT_NAME}</b> Online! Self-Learning Brain + Red/Green Zones Active.")

    if Config.RUN_BACKTEST_ON_START:
        def _startup_train():
            time.sleep(4)
            rep = BacktestEngine.run(days=Config.BACKTEST_DAYS, brain=bot.brain)
            bot.last_backtest_report = rep
            bot.telegram.send(BacktestEngine.format_telegram_report(rep))
            bot.telegram.send(bot.brain.format_telegram_brain())
        threading.Thread(target=_startup_train, daemon=True).start()

    while True:
        time.sleep(30)
