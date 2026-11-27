# config.py
import os
import pytz
from datetime import datetime

class Config:
    # Telegram
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
    
    # MongoDB
    MONGO_URI = os.getenv("MONGO_URI", "")
    MONGO_ENABLED = bool(MONGO_URI)
    
    # Render
    RENDER_URL = os.getenv("RENDER_URL", "")
    PORT = int(os.getenv("PORT", "10000"))
    ADMIN_SECRET = os.getenv("ADMIN_SECRET", "signalboard2024")
    
    # Pairs
    PAIRS = ["BTCUSDC", "ETHUSDC", "SOLUSDC"]
    ENTRY_TF = "15m"
    TREND_TF = "1h"
    
    # TP model
    TP_LEVELS = [1.0, 1.8, 3.0]
    TP_BOOK_PCT = [0.40, 0.30, 0.20]
    
    # Risk
    ATR_MULT_SL = 1.5
    MIN_RR = 1.8
    MIN_CONFIDENCE = 55
    
    # Auto-Adopt
    AUTO_ADOPT_ENABLED = True
    AUTO_ADOPT_MIN_HEALTH = 65
    AUTO_ADOPT_MIN_CONF = 65
    PAPER_MODE = True
    
    # Health
    HEALTH_INTERVAL_SEC = 300
    HEALTH_DEAD_THRESHOLD = 40
    HEALTH_WEAK_THRESHOLD = 65
    
    # Brain Scheduler
    BRAIN_5MIN_SEC = 300
    BRAIN_15MIN_SEC = 900
    BRAIN_1HR_SEC = 3600
    BRAIN_6HR_SEC = 21600
    BRAIN_12HR_SEC = 43200
    BRAIN_24HR_SEC = 86400
    
    # ETF
    ETF_API_ENABLED = os.getenv("ETF_API_ENABLED", "true").lower() == "true"
    
    # Paths
    DB_PATH = "signalboard.db"
    IST = pytz.timezone("Asia/Kolkata")
    FEE_PCT = 0.0004
    SLIPPAGE_PCT = 0.0002

def now_ist():
    return datetime.now(Config.IST)

def now_str():
    return now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
