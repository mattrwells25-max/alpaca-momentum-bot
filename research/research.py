"""Read-only market research with OpenBB and GS Quant. Places no orders.

  * OpenBB (free Cboe feed, delayed): SPY option chain, for implied volatility and put/call volume.
  * GS Quant (offline statistics): realized volatility, RSI and drawdown from Alpaca daily bars.

The useful comparison for an options buyer is implied vs realized volatility: when implied is
well above realized, the options cost more than SPY's recent moves would justify.

Run:  python research/research.py [--out research.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot as stock_bot  # noqa: E402

ET = ZoneInfo("America/New_York")


def chain_summary(rows: list[dict], spot: float, today: dt.date) -> dict:
    """rows: option chain records. Uses the nearest expiry after today: same-day
    implied volatility is unreliable, especially after the close."""
    def day(r):
        return dt.date.fromisoformat(str(r["expiration"])[:10])
    later = [r for r in rows if day(r) > today]
    if not later:
        raise ValueError("no expiries after today in the chain")
    exp = min(day(r) for r in later)
    near = [r for r in later if day(r) == exp]
    priced = [r for r in near if (r.get("implied_volatility") or 0) > 0
              and not math.isnan(r["implied_volatility"])]
    if not priced:
        raise ValueError("no implied volatility in the chain")
    strike = min({r["strike"] for r in priced}, key=lambda k: abs(k - spot))
    ivs = [r["implied_volatility"] for r in priced if r["strike"] == strike]
    vol = {t: sum(int(r.get("volume") or 0) for r in near if str(r["option_type"]).lower() == t)
           for t in ("call", "put")}
    return {"expiry": exp.isoformat(), "atm_strike": strike,
            "implied_vol_pct": round(sum(ivs) / len(ivs) * 100, 1),
            "put_call_volume": round(vol["put"] / vol["call"], 2) if vol["call"] else None,
            "contracts": len(rows)}


def stats(closes: dict[dt.date, float]) -> dict:
    """GS Quant statistics on daily closes."""
    import pandas as pd
    from gs_quant.timeseries import max_drawdown, relative_strength_index, volatility
    s = pd.Series(closes).sort_index()
    return {"realized_vol_22d_pct": round(float(volatility(s, 22).iloc[-1]), 1),
            "rsi_14d": round(float(relative_strength_index(s, 14).iloc[-1]), 1),
            "worst_drawdown_pct": round(float(max_drawdown(s).iloc[-1]) * 100, 1)}


def price_read(implied: float, realized: float) -> str:
    ratio = implied / realized
    return "expensive" if ratio >= 1.25 else "cheap" if ratio <= 0.9 else "fair"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--out", default="research.json")
    args = ap.parse_args(argv)

    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    cfg = stock_bot.Config.load(args.config)
    now = dt.datetime.now(ET)
    result: dict = {"time": now.isoformat(timespec="minutes"), "errors": {}}

    bars = StockHistoricalDataClient(*stock_bot.keys()).get_stock_bars(StockBarsRequest(
        symbol_or_symbols=sorted(set(cfg.universe + ["SPY"])), timeframe=TimeFrame.Day,
        adjustment=Adjustment.ALL, start=now - dt.timedelta(days=200), feed=DataFeed.IEX)).data
    closes = {s: {b.timestamp.astimezone(ET).date(): float(b.close) for b in v} for s, v in bars.items()}

    try:
        result["gs_quant"] = {s: stats(c) for s, c in sorted(closes.items()) if len(c) > 30}
    except Exception as e:
        result["errors"]["gs_quant"] = f"{type(e).__name__}: {e}"
    try:
        from openbb import obb
        rows = obb.cboe.options.chains(symbol="SPY").to_dataframe().to_dict("records")
        spot = closes["SPY"][max(closes["SPY"])]
        result["openbb_spy_options"] = chain_summary(rows, spot, now.date())
    except Exception as e:
        result["errors"]["openbb"] = f"{type(e).__name__}: {e}"

    if "openbb_spy_options" in result and "SPY" in result.get("gs_quant", {}):
        iv = result["openbb_spy_options"]["implied_vol_pct"]
        rv = result["gs_quant"]["SPY"]["realized_vol_22d_pct"]
        result["spy_options_look"] = {"read": price_read(iv, rv), "implied": iv, "realized": rv}

    Path(args.out).write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
