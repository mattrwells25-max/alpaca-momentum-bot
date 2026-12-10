"""Pre-market scanner: finds possible buys before the open. Read-only, places no orders.

For each stock in the universe (plus SPY/QQQ/IWM and any extras in config):
  * Pre-market gap: latest pre-market price vs yesterday's close.
  * Pre-market volume (IEX feed, so small, but useful for ranking).
  * Trend context: above/below the 200-day average and 12-1 month momentum.
  * Latest news headlines since yesterday afternoon.

It lists long candidates (gapping up on a stock that's already in an uptrend),
gap-downs to avoid, and the overall market bias from SPY/QQQ pre-market.

Run:  python scanner.py [--config config.yaml] [--out premarket.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

import bot as stock_bot

ET = ZoneInfo("America/New_York")
INDEXES = ["SPY", "QQQ", "IWM"]


def analyze(sym: str, closes: list[float], pre: list[tuple[float, float]], cfg) -> dict | None:
    """closes: daily closes up to yesterday. pre: [(price, volume)] of today's pre-market minute bars."""
    if not closes or not pre:
        return None
    prev = closes[-1]
    last = pre[-1][0]
    avg = stock_bot.sma(closes, cfg.sma_days)
    mom = stock_bot.momentum(closes, cfg.lookback_days, cfg.skip_days)
    return {"symbol": sym, "prev_close": round(prev, 2), "premarket": round(last, 2),
            "gap_pct": round((last / prev - 1) * 100, 2),
            "pre_volume": int(sum(v for _, v in pre)),
            "above_200d": None if avg is None else last > avg,
            "momentum_12_1": None if mom is None else round(mom * 100, 1)}


def rank(rows: list[dict], min_gap: float, top: int) -> dict:
    stocks = [r for r in rows if r["symbol"] not in INDEXES]
    longs = [r for r in stocks if r["gap_pct"] >= min_gap and r["above_200d"]
             and (r["momentum_12_1"] or 0) > 0]
    # Bigger gap on a stronger trend ranks higher; volume breaks ties.
    longs.sort(key=lambda r: (r["gap_pct"] * (1 + (r["momentum_12_1"] or 0) / 100), r["pre_volume"]),
               reverse=True)
    avoid = sorted([r for r in stocks if r["gap_pct"] <= -min_gap], key=lambda r: r["gap_pct"])
    idx = {r["symbol"]: r["gap_pct"] for r in rows if r["symbol"] in INDEXES}
    spy = idx.get("SPY")
    bias = ("unknown" if spy is None else "up" if spy >= 0.3 else "down" if spy <= -0.3 else "flat")
    return {"market_bias": bias, "index_gaps": idx, "long_candidates": longs[:top],
            "gap_downs": avoid[:top], "scanned": len(rows)}


def main(argv=None) -> int:
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.historical.news import NewsClient
    from alpaca.data.requests import NewsRequest, StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    ap.add_argument("--out", default="premarket.json")
    args = ap.parse_args(argv)

    cfg = stock_bot.Config.load(args.config)
    pm = (yaml.safe_load(Path(args.config).read_text()).get("premarket") or {})
    symbols = sorted(set(cfg.universe + INDEXES + [s.upper() for s in pm.get("extra", [])]))
    keys = stock_bot.keys()
    data = StockHistoricalDataClient(*keys)

    now = dt.datetime.now(ET)
    today_4am = now.replace(hour=4, minute=0, second=0, microsecond=0)
    days = int(max(cfg.lookback_days, cfg.sma_days) * 1.5) + 30
    daily = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=TimeFrame.Day, adjustment=Adjustment.ALL,
        start=today_4am - dt.timedelta(days=days), end=today_4am, feed=DataFeed.IEX)).data
    # IEX has almost no pre-market trades, so use the consolidated (SIP) feed. Free
    # accounts may read SIP data that's at least 15 minutes old; fall back to IEX.
    try:
        minute = data.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=symbols, timeframe=TimeFrame.Minute, start=today_4am,
            end=now - dt.timedelta(minutes=16), feed=DataFeed.SIP)).data
        feed = "sip (15-min delayed)"
    except Exception:
        minute = data.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=symbols, timeframe=TimeFrame.Minute, start=today_4am,
            end=now, feed=DataFeed.IEX)).data
        feed = "iex"

    rows = []
    for s in symbols:
        closes = [float(b.close) for b in daily.get(s, []) if b.timestamp.astimezone(ET).date() < now.date()]
        pre = [(float(b.close), float(b.volume)) for b in minute.get(s, [])]
        r = analyze(s, closes, pre, cfg)
        if r:
            rows.append(r)
    result = rank(rows, float(pm.get("min_gap_pct", 1.0)), int(pm.get("top", 8)))

    picks = [r["symbol"] for r in result["long_candidates"] + result["gap_downs"]]
    if picks:
        try:
            news = NewsClient(*keys).get_news(NewsRequest(
                symbols=",".join(picks), start=now - dt.timedelta(hours=18), limit=50))
            by_sym: dict[str, list] = {}
            for n in news.data.get("news", []):
                for s in n.symbols:
                    if s in picks and len(by_sym.setdefault(s, [])) < 3:
                        by_sym[s].append({"headline": n.headline, "source": n.source, "url": n.url})
            for r in result["long_candidates"] + result["gap_downs"]:
                r["news"] = by_sym.get(r["symbol"], [])
        except Exception as e:
            result["news_error"] = str(e)

    result["time"] = now.isoformat(timespec="minutes")
    result["feed"] = feed
    Path(args.out).write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
