# signals.py
import time
import logging
from typing import List, Optional
from config import Config, now_str
from zones import Candle, ZoneEngine, ETFSentinel
from brain import AdaptiveBrain

log = logging.getLogger("Signals")

class HybridEngine:
    def __init__(self, brain, zones, etf):
        self.brain = brain
        self.zones = zones
        self.etf = etf
    
    def generate(self, coin, c15, c1h) -> Optional[dict]:
        if len(c15) < 50 or len(c1h) < 50:
            return None
        
        ema50 = self._ema([c.c for c in c1h], 50)
        ema200 = self._ema([c.c for c in c1h], 200)
        if not ema50 or not ema200:
            return None
        trend_bull = ema50 > ema200
        
        last = c15[-1]
        zones_15 = self.zones.detect(coin, Config.ENTRY_TF, c15)
        setup, direction, entry = None, None, last.c
        
        for z in zones_15:
            if z.kind == "GREEN" and trend_bull and z.low <= last.c <= z.high * 1.002:
                direction, setup = "LONG", "ZONE_BOUNCE"
                sl = z.low - self._atr(c15) * Config.ATR_MULT_SL
                break
            if z.kind == "RED" and not trend_bull and z.low * 0.998 <= last.c <= z.high:
                direction, setup = "SHORT", "ZONE_BOUNCE"
                sl = z.high + self._atr(c15) * Config.ATR_MULT_SL
                break
        
        if not setup and self.zones.squeeze_detected(c15):
            rh = max(c.h for c in c15[-10:-1])
            rl = min(c.l for c in c15[-10:-1])
            if last.c > rh and trend_bull:
                direction, setup = "LONG", "SQUEEZE_BREAKOUT"
                sl = rl - self._atr(c15) * Config.ATR_MULT_SL
            elif last.c < rl and not trend_bull:
                direction, setup = "SHORT", "SQUEEZE_BREAKOUT"
                sl = rh + self._atr(c15) * Config.ATR_MULT_SL
        
        if not setup:
            return None
        
        if coin == "SOLUSDC" and direction == "LONG" and not self.etf.sol_long_allowed():
            return None
        
        risk = abs(entry - sl)
        if risk <= 0:
            return None
        atr = self._atr(c15)
        
        sign = 1 if direction == "LONG" else -1
        tp1 = entry + risk * Config.TP_LEVELS[0] * sign
        tp2 = entry + risk * Config.TP_LEVELS[1] * sign
        tp3 = entry + risk * Config.TP_LEVELS[2] * sign
        
        base_conf = 55.0
        if setup == "ZONE_BOUNCE":
            z = next((zz for zz in zones_15 if zz.kind ==
                      ("GREEN" if direction == "LONG" else "RED")), None)
            if z:
                base_conf += min(20, z.touches * 4) + min(10, z.strength / 10)
        if setup == "SQUEEZE_BREAKOUT":
            base_conf += 10
        
        confidence = self.brain.score_confidence(setup, coin, base_conf)
        if confidence < self.brain.params["confidence_floor"]:
            return None
        
        reasons = self._build_reasons(coin, direction, setup, entry,
                                       trend_bull, zones_15, c15)
        tv_url = f"https://www.tradingview.com/chart/?symbol=BINANCE:{coin}&interval=15"
        uid = f"{coin}_{setup}_{int(time.time())}"
        
        return {
            "signal_uid": uid, "coin": coin, "direction": direction,
            "setup": setup, "entry": round(entry, 4), "sl": round(sl, 4),
            "tp1": round(tp1, 4), "tp2": round(tp2, 4), "tp3": round(tp3, 4),
            "tp4": None, "atr": round(atr, 4), "confidence": confidence,
            "reasons": reasons, "tv_url": tv_url, "created_at": now_str(),
        }
    
    def _build_reasons(self, coin, direction, setup, entry, trend_bull, zones, candles):
        r = [f"1H trend: EMA50 {'>' if trend_bull else '<'} EMA200 "
             f"({'bullish' if trend_bull else 'bearish'})"]
        if setup == "ZONE_BOUNCE":
            kind = "GREEN support" if direction == "LONG" else "RED resistance"
            r.append(f"15m {kind} bounce @ {entry:.2f}")
            for z in zones:
                if z.kind == ("GREEN" if direction == "LONG" else "RED"):
                    r.append(f"Zone {z.low:.2f}-{z.high:.2f} (t:{z.touches}, s:{z.strength:.0f})")
                    break
        elif setup == "SQUEEZE_BREAKOUT":
            r.append(f"Squeeze breakout @ {entry:.2f}")
        vol_ma = sum(c.v for c in candles[-20:]) / 20
        r.append(f"Volume {candles[-1].v / max(vol_ma, 1e-9):.1f}× vs 20MA")
        if coin == "SOLUSDC":
            etf = self.etf.status()
            r.append(f"ETF flow {etf['net_flow_m']:+.1f}M (sent {etf['score']:+.0f})")
        return r
    
    def _ema(self, vals, period):
        if len(vals) < period:
            return None
        k = 2.0 / (period + 1)
        e = sum(vals[:period]) / period
        for v in vals[period:]:
            e = v * k + e * (1 - k)
        return e
    
    def _atr(self, candles, period=14):
        if len(candles) < period + 1:
            return candles[-1].c * 0.01
        trs = []
        for i in range(1, len(candles)):
            h, l, pc = candles[i].h, candles[i].l, candles[i-1].c
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        return sum(trs[-period:]) / period
    
    def simulate_history(self, coin, c15, c1h, zones):
        outcomes = []
        for i in range(100, len(c15) - 20):
            sig = self.generate(coin, c15[:i], c1h[:max(50, i // 4)])
            if not sig:
                continue
            outcome = self._simulate_trade(sig, c15[i:i+20])
            if outcome is not None:
                outcomes.append({"setup": sig["setup"], "coin": coin, "pnl_r": outcome})
        return outcomes
    
    def _simulate_trade(self, sig, forward):
        entry, sl, tp1 = sig["entry"], sig["sl"], sig["tp1"]
        direction = sig["direction"]
        risk = abs(entry - sl)
        if risk <= 0:
            return None
        for c in forward:
            if direction == "LONG":
                if c.l <= sl:
                    return -1.0
                if c.h >= tp1:
                    return (tp1 - entry) / risk
            else:
                if c.h >= sl:
                    return -1.0
                if c.l <= tp1:
                    return (entry - tp1) / risk
        last_c = forward[-1].c
        return ((last_c - entry) if direction == "LONG" else (entry - last_c)) / risk
