"""Read-only market research with OpenBB and GS Quant. Places no orders.

  * OpenBB (free Nasdaq calendars): US economic events today and tomorrow, and earnings in the next
    7 days for stocks the bot can hold.
  * Alpaca: SPY implied volatility. OpenBB's own option source, Cboe, refuses GitHub's servers.
  * GS Quant (offline statistics): realized volatility, RSI and drawdown from daily bars.

The useful comparison for an options buyer is implied vs realized volatility: when implied is
well above realized, the options cost more than SPY's recent moves would justify.

Run:  python research/research.py [--out research.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot as stock_bot  # noqa: E402
import options_bot  # noqa: E402

ET = ZoneInfo("America/New_York")


def atm_implied_vol(ivs: dict[str, float | None], spot: float) -> dict:
    """ivs: option symbol -> implied volatility. Averages the call and put nearest the
    price at the earliest expiry given."""
    parsed = [(options_bot.parse_occ(s), v) for s, v in ivs.items() if v and v > 0]
    parsed = [(p, v) for p, v in parsed if p]
    if not parsed:
        raise ValueError("no implied volatility in the chain")
    exp = min(p[1] for p, _ in parsed)
    near = [(p[3], v) for p, v in parsed if p[1] == exp]
    strike = min({k for k, _ in near}, key=lambda k: abs(k - spot))
    vals = [v for k, v in near if k == strike]
    return {"expiry": str(exp), "atm_strike": strike,
            "implied_vol_pct": round(sum(vals) / len(vals) * 100, 1)}


def feed_days(today: dt.date) -> tuple[list[dt.date], list[dt.date]]:
    """Nasdaq files each day's events under the NEXT date (checked Dec 28, 2026: that day's
    trade data and 2-year auction, already with results, were labelled Dec 29). Returns the
    feed dates to request for today and tomorrow, and the weekdays that can't be fetched:
    OpenBB skips weekend feed dates, so Friday's events (filed under Saturday) are missing."""
    wanted = [d for d in (today, today + dt.timedelta(days=1)) if d.weekday() < 5]
    ask = [d + dt.timedelta(days=1) for d in wanted if d.weekday() != 4]
    return ask, [d for d in wanted if d.weekday() == 4]


def us_events(rows: list[dict], now: dt.datetime) -> list[dict]:
    """US events with the feed's one-day date shift undone. now: naive Eastern time."""
    out = []
    for r in rows:
        if str(r.get("country")).strip().lower().replace("_", " ") not in ("united states", "us", "usa"):
            continue
        when = dt.datetime.fromisoformat(str(r["date"])[:19]) - dt.timedelta(days=1)
        e = {"time_et": when.isoformat(sep=" ", timespec="minutes"), "event": str(r["event"]).strip()}
        for k in ("consensus", "previous", "actual"):
            v = str(r.get(k)).strip()
            if v not in ("", "-", "nan", "None"):
                e[k] = v
        if "actual" in e and when.date() > now.date():
            raise ValueError(f"{e['event']} has a result before its date: the feed's date labels changed")
        out.append(e)
    return sorted(out, key=lambda e: e["time_et"])


def retry(call, tries: int = 3):
    for i in range(tries):
        try:
            return call().to_dataframe().reset_index().to_dict("records")
        except Exception:
            if i == tries - 1:
                raise


def held_earnings(rows: list[dict], universe: list[str]) -> list[dict]:
    names = {u.replace(".", "").replace("/", "") for u in universe}
    return [{"symbol": r["symbol"], "date": str(r["report_date"])[:10], "when": str(r.get("reporting_time"))}
            for r in rows if str(r["symbol"]).replace(".", "").replace("/", "") in names]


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
    from openbb import obb
    try:
        ask, missing = feed_days(now.date())
        events = retry(lambda: obb.nasdaq.economy.calendar(start_date=ask[0], end_date=ask[-1])) if ask else []
        result["us_events_today_and_tomorrow"] = us_events(events, now.replace(tzinfo=None))
        result["events_scanned"] = len(events)
        if missing:
            result["events_unavailable_for"] = [d.isoformat() for d in missing]
    except Exception as e:
        result["errors"]["openbb_events"] = f"{type(e).__name__}: {e}"
    try:
        reports = retry(lambda: obb.nasdaq.equity.calendar.earnings(
            start_date=now.date(), end_date=now.date() + dt.timedelta(days=7)))
        result["earnings_next_7_days"] = held_earnings(reports, cfg.universe)
        result["earnings_scanned"] = len(reports)
    except Exception as e:
        result["errors"]["openbb_earnings"] = f"{type(e).__name__}: {e}"
    try:
        from alpaca.data.enums import OptionsFeed
        from alpaca.data.historical.option import OptionHistoricalDataClient
        from alpaca.data.requests import OptionChainRequest
        # Starts tomorrow: implied volatility is unreliable on the day an option expires.
        chain = OptionHistoricalDataClient(*stock_bot.keys()).get_option_chain(OptionChainRequest(
            underlying_symbol="SPY", feed=OptionsFeed.INDICATIVE,
            expiration_date_gte=now.date() + dt.timedelta(days=1),
            expiration_date_lte=now.date() + dt.timedelta(days=5)))
        spot = closes["SPY"][max(closes["SPY"])]
        atm = atm_implied_vol({s: o.implied_volatility for s, o in chain.items()}, spot)
        rv = result["gs_quant"]["SPY"]["realized_vol_22d_pct"]
        result["spy_options"] = {**atm, "realized_vol_22d_pct": rv,
                                 "read": price_read(atm["implied_vol_pct"], rv)}
    except Exception as e:
        result["errors"]["spy_options"] = f"{type(e).__name__}: {e}"

    Path(args.out).write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
