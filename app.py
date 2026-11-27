# app.py
import logging
import threading
import time
import traceback
import sys
import requests
from config import Config, now_str
from database import BrainMemoryDB
from brain import AdaptiveBrain, BrainScheduler
from zones import ZoneEngine, ETFSentinel, MarketDataFetcher
from signals import HybridEngine
from health import SignalHealthCheck, AutoSignalAdopter
from backtest import BacktestEngine
from telegram_bot import Telegram
from live_bot import SignalBoardBot
import dashboard
from dashboard import app, COMPONENTS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger("App")


def main():
    log.info("=" * 60)
    log.info("SIGNALBOARD ULTRA V2 — STARTING")
    log.info("=" * 60)
    
    db = BrainMemoryDB(Config.DB_PATH)
    fetcher = MarketDataFetcher()
    zones = ZoneEngine()
    etf = ETFSentinel()
    brain = AdaptiveBrain(db)
    hybrid = HybridEngine(brain, zones, etf)
    health = SignalHealthCheck(brain, zones, etf, hybrid, fetcher)
    adopter = AutoSignalAdopter(db, health)
    telegram = Telegram(Config.TELEGRAM_BOT_TOKEN, Config.TELEGRAM_CHAT_ID)
    backtest = BacktestEngine(hybrid, zones, fetcher)
    bot = SignalBoardBot(brain, zones, etf, hybrid, fetcher,
                         health, adopter, db, telegram)
    
    # Wire into dashboard
    COMPONENTS.update({
        "db": db, "brain": brain, "zones": zones, "etf": etf,
        "hybrid": hybrid, "health": health, "adopter": adopter,
        "telegram": telegram, "backtest": backtest, "bot": bot,
        "fetcher": fetcher, "start_ts": time.time(),
        "last_health_ts": 0,
    })
    
    # Pre-train
    threading.Thread(
        target=lambda: brain.pretrain_30d(fetcher, zones, hybrid),
        daemon=True, name="Pretrain"
    ).start()
    
    # ETF refresh loop
    def etf_loop():
        while True:
            etf.refresh()
            time.sleep(900)
    threading.Thread(target=etf_loop, daemon=True, name="ETF").start()
    
    # Brain scheduler
    sched = BrainScheduler(brain, {
        "health_check_all": bot.health_check_all,
        "rescan_zones": bot.rescan_zones,
        "daily_report": bot.daily_report,
    })
    sched.start()
    
    # Live bot
    bot.start()
    
    # Keep-alive
    if Config.RENDER_URL:
        def keepalive():
            while True:
                try:
                    requests.get(f"{Config.RENDER_URL}/health", timeout=10)
                except Exception:
                    pass
                time.sleep(300)
        threading.Thread(target=keepalive, daemon=True, name="Ping").start()
    
    log.info("Dashboard: %s/dashboard", Config.RENDER_URL or "/dashboard")
    app.run(host="0.0.0.0", port=Config.PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.critical("FATAL: %s\n%s", e, traceback.format_exc())
        sys.exit(1)
