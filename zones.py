# zones.py
import time
import threading
import logging
import requests
from dataclasses import dataclass
from typing import Dict, List, Optional
from config import Config

log = logging.getLogger("Zones")

@dataclass
class Candle:
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float

@dataclass
class Zone:
    kind: str   # GREEN / RED
    low: float
    high: float
    touches: int
    strength: float
    coin: str
    broken: bool = False


class MarketDataFetcher:
    BASE = "https://api.binance.com"
    
    def fetch_historical(self, coin, tf, limit):
        url = f"{self.BASE}/api/v3/klines"
        out = []
        end = None
        while len(out) < limit:
            p = {"symbol": coin, "interval": tf, "limit": min(limit - len(out), 1000)}
            if end:
                p["endTime"] = end
            r = requests.get(url, params=p, timeout=15)
            r.raise_for_status()
            batch = r.json()
            if not batch:
                break
            for k in batch:
                out.append(Candle(int(k[0]) // 1000, float(k[1]), float(k[2]),
                                  float(k[3]), float(k[4]), float(k[5])))
            end = int(batch[0][0]) - 1
            if len(batch) < 100:
                break
        out.sort(key=lambda c: c.t)
        return out[-limit:]
    
    def fetch_latest(self, coin, tf, limit=200):
        r = requests.get(f"{self.BASE}/api/v3/klines",
                         params={"symbol": coin, "interval": tf, "limit": limit},
                         timeout=10)
        r.raise_for_status()
        return [Candle(int(k[0]) // 1000, float(k[1]), float(k[2]),
                       float(k[3]), float(k[4]), float(k[5])) for k in r.json()]
    
    def fetch_price(self, coin):
        r = requests.get(f"{self.BASE}/api/v3/ticker/price",
                         params={"symbol": coin}, timeout=5)
        r.raise_for_status()
        return float(r.json()["price"])


class ETFSentinel:
    """SOL ETF flow + news sentiment tracker."""
    
    def __init__(self):
        self.cache = {"score": 0, "net_flow_m": 0, "ts": 0}
        self.lock = threading.RLock()
    
    def refresh(self):
        if not Config.ETF_API_ENABLED:
            return
        try:
            net_flow = 18.2  # stub — replace with real API
            sentiment = 42.0
            score = max(-100, min(100, net_flow * 0.5 + sentiment * 0.5))
            with self.lock:
                self.cache = {"score": round(score, 1),
                              "net_flow_m": round(net_flow, 2),
                              "ts": time.time()}
        except Exception as e:
            log.warning("ETF refresh failed: %s", e)
    
    def sol_long_allowed(self):
        with self.lock:
            return self.cache["net_flow_m"] > -10.0
    
    def status(self):
        with self.lock:
            return dict(self.cache)


class ZoneEngine:
    def __init__(self):
        self.zones = {}
        self.lock = threading.RLock()
    
    def detect(self, coin, tf, candles):
        if len(candles) < 50:
            return []
        highs = [c.h for c in candles]
        lows = [c.l for c in candles]
        closes = [c.c for c in candles]
        vols = [c.v for c in candles]
        vol_ma = sum(vols[-20:]) / 20 if len(vols) >= 20 else 1.0
        
        zones = []
        for i in range(5, len(candles) - 5):
            if highs[i] == max(highs[i-5:i+6]):
                z_h = highs[i]
                z_l = min(lows[i-2:i+3])
                t = self._touches(highs, lows, z_l, z_h, i)
                s = min(100, t * 20 + (vols[i] / vol_ma) * 20)
                zones.append(Zone("RED", z_l, z_h, t, s, coin))
            if lows[i] == min(lows[i-5:i+6]):
                z_l = lows[i]
                z_h = max(highs[i-2:i+3])
                t = self._touches(highs, lows, z_l, z_h, i)
                s = min(100, t * 20 + (vols[i] / vol_ma) * 20)
                zones.append(Zone("GREEN", z_l, z_h, t, s, coin))
        
        last = closes[-1]
        zones = [z for z in zones if not (
            (z.kind == "RED" and last > z.high * 1.001) or
            (z.kind == "GREEN" and last < z.low * 0.999)
        )]
        zones.sort(key=lambda z: z.strength, reverse=True)
        reds = [z for z in zones if z.kind == "RED"][:3]
        greens = [z for z in zones if z.kind == "GREEN"][:3]
        final = reds + greens
        with self.lock:
            self.zones[f"{coin}_{tf}"] = final
        return final
    
    def _touches(self, highs, lows, z_l, z_h, pivot):
        cnt = 0
        for j in range(max(0, pivot - 40), pivot):
            if lows[j] <= z_h and highs[j] >= z_l:
                cnt += 1
        return cnt
    
    def get_zones(self, coin, tf):
        with self.lock:
            return list(self.zones.get(f"{coin}_{tf}", []))
    
    def squeeze_detected(self, candles):
        if len(candles) < 30:
            return False
        closes = [c.c for c in candles[-20:]]
        ma = sum(closes) / 20
        var = sum((c - ma) ** 2 for c in closes) / 20
        std = var ** 0.5
        bw = (4 * std) / ma if ma else 0
        widths = []
        for i in range(20, len(candles)):
            wc = [c.c for c in candles[i-20:i]]
            wma = sum(wc) / 20
            wvar = sum((c - wma) ** 2 for c in wc) / 20
            widths.append((4 * (wvar ** 0.5)) / wma if wma else 0)
        if not widths:
            return False
        widths.sort()
        p20 = widths[int(len(widths) * 0.2)]
        return bw < p20
