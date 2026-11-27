# database.py
import sqlite3
import json
import threading
import logging
from typing import Optional, List, Dict
from config import Config, now_str

try:
    from pymongo import MongoClient
    MONGO_AVAILABLE = True
except ImportError:
    MONGO_AVAILABLE = False

log = logging.getLogger("DB")

class BrainMemoryDB:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.RLock()
        self.mongo = None
        self._init_sqlite()
        self._init_mongo()
    
    def _conn(self):
        c = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)
        c.row_factory = sqlite3.Row
        return c
    
    def _init_sqlite(self):
        with self.lock, self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_uid TEXT UNIQUE, coin TEXT, direction TEXT, setup TEXT,
                entry REAL, sl REAL, tp1 REAL, tp2 REAL, tp3 REAL, tp4 REAL,
                atr REAL, confidence REAL, health_score REAL,
                reasons TEXT, tv_url TEXT, created_at TEXT, state TEXT
            );
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id TEXT UNIQUE, signal_uid TEXT, coin TEXT, direction TEXT,
                entry REAL, sl REAL, orig_sl REAL,
                tp1 REAL, tp2 REAL, tp3 REAL, tp4 REAL,
                qty_pct REAL, tp1_hit INTEGER DEFAULT 0, tp2_hit INTEGER DEFAULT 0,
                tp3_hit INTEGER DEFAULT 0, be_locked INTEGER DEFAULT 0,
                trailing_sl REAL, pnl_r REAL DEFAULT 0, status TEXT,
                adopted_by TEXT, adopted_at TEXT, closed_at TEXT, close_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS health_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_uid TEXT, score REAL, f1 REAL, f2 REAL, f3 REAL,
                f4 REAL, f5 REAL, f6 REAL, status TEXT, checked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS brain_scorecard (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                setup TEXT, coin TEXT, win_rate REAL DEFAULT 0,
                avg_r REAL DEFAULT 0, sample INTEGER DEFAULT 0,
                live_weight REAL DEFAULT 1.0, shadow INTEGER DEFAULT 0,
                updated_at TEXT, UNIQUE(setup, coin)
            );
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id TEXT, rule_name TEXT, old_value REAL, new_value REAL,
                note TEXT, created_at TEXT
            );
            """)
            c.commit()
        log.info("SQLite ready")
    
    def _init_mongo(self):
        if not Config.MONGO_ENABLED or not MONGO_AVAILABLE:
            return
        try:
            client = MongoClient(Config.MONGO_URI, serverSelectionTimeoutMS=5000)
            client.admin.command("ping")
            self.mongo = client["signalboard_ultra"]
            log.info("MongoDB connected")
        except Exception as e:
            log.error("Mongo failed: %s", e)
    
    def insert_signal(self, sig: dict):
        with self.lock, self._conn() as c:
            c.execute("""INSERT OR REPLACE INTO signals
              (signal_uid, coin, direction, setup, entry, sl, tp1, tp2, tp3, tp4,
               atr, confidence, health_score, reasons, tv_url, created_at, state)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                sig["signal_uid"], sig["coin"], sig["direction"], sig["setup"],
                sig["entry"], sig["sl"], sig["tp1"], sig["tp2"], sig["tp3"],
                sig.get("tp4"), sig["atr"], sig["confidence"],
                sig.get("health_score", 0), json.dumps(sig.get("reasons", [])),
                sig.get("tv_url", ""), sig.get("created_at", now_str()),
                sig.get("state", "live")
            ))
            c.commit()
        self._mongo_sync("signals", sig)
    
    def insert_trade(self, t: dict):
        with self.lock, self._conn() as c:
            c.execute("""INSERT INTO trades
              (trade_id, signal_uid, coin, direction, entry, sl, orig_sl,
               tp1, tp2, tp3, tp4, qty_pct, trailing_sl, status, adopted_by, adopted_at)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                t["trade_id"], t["signal_uid"], t["coin"], t["direction"],
                t["entry"], t["sl"], t["orig_sl"], t["tp1"], t["tp2"],
                t["tp3"], t.get("tp4"), 1.0, t["sl"], "OPEN",
                t.get("adopted_by", "bot"), now_str()
            ))
            c.commit()
        self._mongo_sync("trades", t)
    
    def get_open_trades(self) -> List[dict]:
        with self.lock, self._conn() as c:
            rows = c.execute("SELECT * FROM trades WHERE status='OPEN'").fetchall()
        return [dict(r) for r in rows]
    
    def get_live_signals(self) -> List[dict]:
        with self.lock, self._conn() as c:
            rows = c.execute("SELECT * FROM signals WHERE state='live'").fetchall()
        return [dict(r) for r in rows]
    
    def close_trade(self, trade_id: str, pnl_r: float, reason: str):
        with self.lock, self._conn() as c:
            c.execute("""UPDATE trades SET status=?, pnl_r=?, closed_at=?, close_reason=?
                         WHERE trade_id=?""", (
                "CLOSED_WIN" if pnl_r > 0 else "CLOSED_LOSS",
                pnl_r, now_str(), reason, trade_id
            ))
            c.commit()
    
    def cancel_trade(self, trade_id: str):
        with self.lock, self._conn() as c:
            c.execute("""UPDATE trades SET status='CANCELLED', closed_at=?, close_reason='manual_cancel'
                         WHERE trade_id=? AND status='OPEN'""", (now_str(), trade_id))
            c.commit()
    
    def update_signal_state(self, uid: str, state: str):
        with self.lock, self._conn() as c:
            c.execute("UPDATE signals SET state=? WHERE signal_uid=?", (state, uid))
            c.commit()
    
    def update_trade_tp(self, trade_id: str, field: str):
        with self.lock, self._conn() as c:
            c.execute(f"UPDATE trades SET {field}=1 WHERE trade_id=?", (trade_id,))
            c.commit()
    
    def update_trade_sl(self, trade_id: str, new_sl: float, be: bool = False):
        with self.lock, self._conn() as c:
            c.execute("""UPDATE trades SET sl=?, trailing_sl=?, be_locked=?
                         WHERE trade_id=?""", (new_sl, new_sl, 1 if be else 0, trade_id))
            c.commit()
    
    def log_health(self, uid: str, f: dict, status: str):
        with self.lock, self._conn() as c:
            c.execute("""INSERT INTO health_log
              (signal_uid, score, f1, f2, f3, f4, f5, f6, status, checked_at)
              VALUES (?,?,?,?,?,?,?,?,?,?)""", (
                uid, f["score"], f["f1"], f["f2"], f["f3"], f["f4"],
                f["f5"], f["f6"], status, now_str()
            ))
            c.commit()
    
    def get_latest_health(self, uid: str) -> Optional[dict]:
        with self.lock, self._conn() as c:
            row = c.execute("SELECT * FROM health_log WHERE signal_uid=? ORDER BY id DESC LIMIT 1",
                            (uid,)).fetchone()
        return dict(row) if row else None
    
    def upsert_scorecard(self, setup, coin, wr, avg_r, sample, live_weight, shadow):
        with self.lock, self._conn() as c:
            c.execute("""INSERT INTO brain_scorecard
              (setup, coin, win_rate, avg_r, sample, live_weight, shadow, updated_at)
              VALUES (?,?,?,?,?,?,?,?)
              ON CONFLICT(setup, coin) DO UPDATE SET
                win_rate=excluded.win_rate, avg_r=excluded.avg_r,
                sample=excluded.sample, live_weight=excluded.live_weight,
                shadow=excluded.shadow, updated_at=excluded.updated_at""", (
                setup, coin, wr, avg_r, sample, live_weight,
                1 if shadow else 0, now_str()
            ))
            c.commit()
    
    def get_scorecard(self, setup, coin) -> Optional[dict]:
        with self.lock, self._conn() as c:
            row = c.execute("SELECT * FROM brain_scorecard WHERE setup=? AND coin=?",
                            (setup, coin)).fetchone()
        return dict(row) if row else None
    
    def get_all_scorecard(self) -> List[dict]:
        with self.lock, self._conn() as c:
            rows = c.execute("SELECT * FROM brain_scorecard").fetchall()
        return [dict(r) for r in rows]
    
    def add_lesson(self, trade_id, rule, old, new, note):
        with self.lock, self._conn() as c:
            c.execute("""INSERT INTO lessons (trade_id, rule_name, old_value, new_value, note, created_at)
                         VALUES (?,?,?,?,?,?)""", (trade_id, rule, old, new, note, now_str()))
            c.commit()
    
    def stats_overall(self):
        with self.lock, self._conn() as c:
            total = c.execute("SELECT COUNT(*) FROM trades WHERE status LIKE 'CLOSED%'").fetchone()[0]
            wins = c.execute("SELECT COUNT(*) FROM trades WHERE status='CLOSED_WIN'").fetchone()[0]
            losses = c.execute("SELECT COUNT(*) FROM trades WHERE status='CLOSED_LOSS'").fetchone()[0]
            pnl = c.execute("SELECT COALESCE(SUM(pnl_r),0) FROM trades").fetchone()[0]
        wr = (wins / total * 100) if total > 0 else 0
        return {"total": total, "wins": wins, "losses": losses,
                "win_rate": round(wr, 1), "total_r": round(pnl, 2)}
    
    def _mongo_sync(self, collection, doc):
        if not self.mongo:
            return
        try:
            d = dict(doc)
            d["_synced_at"] = now_str()
            self.mongo[collection].insert_one(d)
        except Exception as e:
            log.warning("Mongo sync failed: %s", e)
