# backtest.py
import logging
from config import Config, now_str
from zones import MarketDataFetcher, ZoneEngine
from signals import HybridEngine

log = logging.getLogger("Backtest")

class BacktestEngine:
    def __init__(self, hybrid, zones, fetcher):
        self.hybrid = hybrid
        self.zones = zones
        self.fetcher = fetcher
    
    def run_30d(self):
        log.info("Backtest START (30d)")
        all_trades = []
        per_coin = {}
        for coin in Config.PAIRS:
            try:
                c15 = self.fetcher.fetch_historical(coin, Config.ENTRY_TF, 2880)
                c1h = self.fetcher.fetch_historical(coin, Config.TREND_TF, 720)
                sigs = 0
                coin_trades = []
                for i in range(100, len(c15) - 20):
                    sig = self.hybrid.generate(coin, c15[:i], c1h[:max(50, i // 4)])
                    if not sig:
                        continue
                    sigs += 1
                    out = self.hybrid._simulate_trade(sig, c15[i:i+20])
                    if out is not None:
                        coin_trades.append(out)
                        all_trades.append(out)
                per_coin[coin] = {"signals": sigs, "trades": len(coin_trades)}
            except Exception as e:
                log.error("Backtest %s: %s", coin, e)
        
        if not all_trades:
            return {"error": "no trades"}
        
        wins = sum(1 for r in all_trades if r > 0)
        losses = len(all_trades) - wins
        gw = sum(r for r in all_trades if r > 0)
        gl = abs(sum(r for r in all_trades if r < 0))
        pf = gw / max(gl, 1e-9)
        wr = wins / len(all_trades) * 100
        
        eq, peak, mdd = 0, 0, 0
        for r in all_trades:
            eq += r
            peak = max(peak, eq)
            mdd = min(mdd, eq - peak)
        
        mean_r = sum(all_trades) / len(all_trades)
        var = sum((r - mean_r) ** 2 for r in all_trades) / max(len(all_trades) - 1, 1)
        std = var ** 0.5
        sharpe = mean_r / std if std > 0 else 0
        
        return {
            "total_trades": len(all_trades), "wins": wins, "losses": losses,
            "win_rate": round(wr, 1), "profit_factor": round(pf, 2),
            "max_drawdown_r": round(mdd, 2), "sharpe": round(sharpe, 2),
            "total_r": round(sum(all_trades), 2), "per_coin": per_coin,
            "run_at": now_str(),
        }
