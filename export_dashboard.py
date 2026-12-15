"""Export account data for the dashboard. Read-only: this script never places,
changes or cancels an order.

Writes one JSON file (default dashboard/data.json) with:
  account       equity, cash, buying power, today's change
  equity_curve  daily equity and P&L for up to a year
  intraday      today's equity in 5-minute steps
  daily_pnl     one row per trading day: P&L, P&L %, realized P&L, trade count
  positions     every open position, stocks and options
  orders        the last 300 orders, any status
  fills         every fill (trade execution) on record
  round_trips   closed trades with their profit or loss
  momentum      the stock bot's 12-1 momentum scores for its whole universe
  screener      option contracts on a watchlist, scored by simple rules.
                These are screens, not advice.

Keys come from env vars ALPACA_API_KEY and ALPACA_SECRET_KEY, as for the bots.
Run:  python export_dashboard.py [--out dashboard/data.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

import bot as stock_bot
import options_bot

ET = ZoneInfo("America/New_York")

DEFAULT_WATCHLIST = ["SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL",
                     "TSLA", "AMD", "PLTR", "SOFI", "F", "BAC", "INTC", "NIO", "T"]


# ------------------------------------------------------------ pure helpers ---

def _f(x, nd=4):
    """float or None, rounded, never NaN (NaN isn't valid JSON)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else round(v, nd)


def round_trips(fills: list[dict]) -> list[dict]:
    """Match buys to sells per symbol (FIFO) and return closed trades with P&L."""
    lots: dict[str, list[list[float]]] = {}
    out = []
    for f in sorted(fills, key=lambda f: str(f.get("transaction_time", ""))):
        sym, qty, px = f["symbol"], float(f["qty"]), float(f["price"])
        mult = 100 if options_bot.is_option(sym) else 1
        when = str(f.get("transaction_time", ""))
        if f["side"] == "buy":
            lots.setdefault(sym, []).append([qty, px, when])
            continue
        q, cost, opened = qty, 0.0, None
        book = lots.get(sym, [])
        while q > 1e-9 and book:
            lot = book[0]
            take = min(q, lot[0])
            cost += take * lot[1]
            opened = opened or lot[2]
            lot[0] -= take
            q -= take
            if lot[0] <= 1e-9:
                book.pop(0)
        matched = qty - q
        if matched <= 0:
            continue
        proceeds = matched * px
        out.append({"symbol": sym, "kind": "option" if mult == 100 else "stock",
                    "opened": opened, "closed": when, "qty": _f(matched),
                    "entry": _f(cost / matched), "exit": _f(px),
                    "pnl": _f((proceeds - cost) * mult, 2),
                    "pnl_pct": _f((proceeds / cost - 1) * 100, 2) if cost else None})
    return out


def daily_rows(timestamps, equity, pl, plpc, trips: list[dict], fills: list[dict]) -> list[dict]:
    """One row per day from Alpaca's daily portfolio history plus realized trades."""
    realized: dict[str, float] = {}
    for t in trips:
        d = str(t["closed"])[:10]
        realized[d] = realized.get(d, 0.0) + (t["pnl"] or 0.0)
    counts: dict[str, int] = {}
    for f in fills:
        d = str(f.get("transaction_time", ""))[:10]
        counts[d] = counts.get(d, 0) + 1
    rows = []
    for ts, eq, p, pc in zip(timestamps or [], equity or [], pl or [], plpc or []):
        if eq is None or (not rows and not eq):  # skip days before the account existed
            continue
        d = dt.datetime.fromtimestamp(ts, ET).date().isoformat()
        rows.append({"date": d, "equity": _f(eq, 2), "pnl": _f(p, 2),
                     "pnl_pct": _f((pc or 0) * 100, 3), "realized": _f(realized.get(d, 0.0), 2),
                     "fills": counts.get(d, 0)})
    return rows


def score_contract(c: dict, trend: dict | None) -> tuple[float, list[str]]:
    """0-100 screen score from liquidity, delta, cost and trend. Rules, not advice."""
    s, why = 50.0, []
    sp = c.get("spread_pct")
    if sp is not None:
        s += max(-25, 20 - sp)          # tight spreads are cheaper to get in and out of
        if sp <= 10:
            why.append("tight spread")
    d = abs(c.get("delta") or 0)
    if 0.25 <= d <= 0.6:
        s += 12
        why.append("moderate delta")
    elif d and d < 0.1:
        s -= 12
        why.append("long shot")
    be = c.get("breakeven_move_pct")
    if be is not None:
        s += max(-15, 8 - be * 2)        # less movement needed to break even
    if trend:
        up = (trend.get("ret_20d") or 0) > 0 and trend.get("above_sma20")
        down = (trend.get("ret_20d") or 0) < 0 and not trend.get("above_sma20")
        if (c["type"] == "call" and up) or (c["type"] == "put" and down):
            s += 10
            why.append("matches trend")
        elif (c["type"] == "call" and down) or (c["type"] == "put" and up):
            s -= 8
    if (c.get("dte") or 0) <= 1:
        s -= 5
        why.append("expires within a day")
    return round(max(0.0, min(100.0, s)), 1), why


def trend_of(closes: list[float]) -> dict:
    if len(closes) < 21:
        return {}
    sma20 = sum(closes[-20:]) / 20
    return {"last": _f(closes[-1], 2), "ret_5d": _f((closes[-1] / closes[-6] - 1) * 100, 2),
            "ret_20d": _f((closes[-1] / closes[-21] - 1) * 100, 2),
            "above_sma20": closes[-1] > sma20, "spark": [_f(x, 2) for x in closes[-30:]]}


# ------------------------------------------------------------------ broker ---

def _ts(x):
    return x.isoformat() if hasattr(x, "isoformat") else (str(x) if x is not None else None)


def export(cfg_path: str, live: bool = False, market: bool = True) -> dict:
    """live=True reads the real-money account (LIVE_ALPACA_* keys); market=False skips
    the market-wide parts (momentum, trends, screener), which don't depend on the account."""
    from alpaca.data.enums import Adjustment, DataFeed, OptionsFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.historical.option import OptionHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest, StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest, GetPortfolioHistoryRequest

    raw = yaml.safe_load(Path(cfg_path).read_text())
    scfg = stock_bot.Config.load(cfg_path)
    ocfg = raw.get("options", {})
    dcfg = raw.get("dashboard", {}) or {}
    watch = [s.upper() for s in dcfg.get("screener_symbols", DEFAULT_WATCHLIST)]
    max_dte = int(dcfg.get("screener_max_dte", 45))
    band = float(dcfg.get("screener_strike_band_pct", 10)) / 100
    per_symbol = int(dcfg.get("screener_per_symbol", 40))

    if live:
        import os
        from alpaca.trading.client import TradingClient
        keys = (os.environ.get("LIVE_ALPACA_API_KEY"), os.environ.get("LIVE_ALPACA_SECRET_KEY"))
        if not all(keys):
            raise SystemExit("LIVE_ALPACA_API_KEY and LIVE_ALPACA_SECRET_KEY must be set")
        # Read-only: this script never submits orders, so the bots' live lock isn't needed.
        client = TradingClient(*keys, paper=False)
    else:
        client = stock_bot.make_client(scfg)  # same live-money lock as the bots
        keys = stock_bot.keys()
    clock = client.get_clock()
    now = clock.timestamp
    today = now.astimezone(ET).date()
    errors: list[str] = []

    a = client.get_account()
    account = {k: _f(getattr(a, k, None), 2) for k in
               ("equity", "last_equity", "cash", "buying_power", "long_market_value",
                "portfolio_value", "non_marginable_buying_power", "initial_margin")}
    account.update({"status": str(getattr(a.status, "value", a.status)),
                    "options_trading_level": getattr(a, "options_trading_level", None),
                    "blocked": bool(a.trading_blocked or a.account_blocked),
                    "created_at": _ts(getattr(a, "created_at", None))})

    def history(period, timeframe):
        try:
            h = client.get_portfolio_history(GetPortfolioHistoryRequest(
                period=period, timeframe=timeframe))
            return h
        except Exception as e:
            errors.append(f"portfolio history {period}/{timeframe}: {e}")
            return None

    fills = options_bot.fetch_fills(client)
    fills = [{"symbol": f["symbol"], "side": f["side"], "qty": f["qty"], "price": f["price"],
              "transaction_time": f.get("transaction_time"), "order_id": f.get("order_id")}
             for f in fills]
    trips = round_trips(fills)

    daily = history("1A", "1D")
    daily_pnl = daily_rows(daily.timestamp, daily.equity, daily.profit_loss,
                           daily.profit_loss_pct, trips, fills) if daily else []
    # Alpaca's daily history can lag until after the close: add today's live row.
    td = today.isoformat()
    if account["equity"] and (not daily_pnl or daily_pnl[-1]["date"] < td):
        pnl = (account["equity"] or 0) - (account["last_equity"] or 0)
        base = account["last_equity"] or 0
        daily_pnl.append({"date": td, "equity": account["equity"], "pnl": _f(pnl, 2),
                          "pnl_pct": _f(pnl / base * 100, 3) if base else 0.0,
                          "realized": _f(sum(t["pnl"] or 0 for t in trips
                                             if str(t["closed"])[:10] == td), 2),
                          "fills": sum(1 for f in fills
                                       if str(f.get("transaction_time", ""))[:10] == td),
                          "live": True})
    intra = history("1D", "5Min")
    intraday = [{"t": t, "equity": _f(e, 2)} for t, e in
                zip(intra.timestamp or [], intra.equity or []) if e is not None] if intra else []

    positions = []
    for p in client.get_all_positions():
        positions.append({
            "symbol": p.symbol, "kind": "option" if options_bot.is_option(p.symbol) else "stock",
            "qty": _f(p.qty), "avg_entry": _f(p.avg_entry_price), "price": _f(p.current_price),
            "market_value": _f(p.market_value, 2), "cost_basis": _f(p.cost_basis, 2),
            "unrealized_pl": _f(p.unrealized_pl, 2), "unrealized_plpc": _f(
                (float(p.unrealized_plpc or 0)) * 100, 2),
            "intraday_pl": _f(p.unrealized_intraday_pl, 2),
            "change_today_pct": _f(float(p.change_today or 0) * 100, 2)})

    orders = []
    for o in client.get_orders(GetOrdersRequest(status=QueryOrderStatus.ALL, limit=300,
                                                direction="desc")):
        orders.append({"symbol": o.symbol, "side": str(getattr(o.side, "value", o.side)),
                       "type": str(getattr(o.order_type, "value", o.order_type)),
                       "status": str(getattr(o.status, "value", o.status)),
                       "qty": _f(o.qty), "notional": _f(o.notional, 2),
                       "filled_qty": _f(o.filled_qty), "filled_avg_price": _f(o.filled_avg_price),
                       "limit_price": _f(o.limit_price), "submitted_at": _ts(o.submitted_at),
                       "filled_at": _ts(o.filled_at),
                       "bot": "options" if options_bot.is_option(o.symbol) else "stocks"})

    # Daily closes for the stock universe and the watchlist (momentum + trends).
    data = StockHistoricalDataClient(*keys)
    if not market:
        watch = []
    syms = sorted(set(scfg.universe + [scfg.regime_symbol] + watch)) if market else []
    closes: dict[str, list[float]] = {}
    try:
        if syms:
            days = int(max(scfg.lookback_days, scfg.sma_days) * 1.5) + 30
            bars = data.get_stock_bars(StockBarsRequest(
                symbol_or_symbols=syms, timeframe=TimeFrame.Day,
                start=dt.datetime.combine(today - dt.timedelta(days=days), dt.time()),
                adjustment=Adjustment.ALL, feed=DataFeed.IEX)).data
            closes = {s: [float(b.close) for b in v] for s, v in bars.items()}
    except Exception as e:
        errors.append(f"stock bars: {e}")

    held, diag = stock_bot.pick_targets(scfg, closes) if closes else ([], {})
    momentum = []
    for s in (scfg.universe if market else []):
        c = closes.get(s, [])
        m = stock_bot.momentum(c, scfg.lookback_days, scfg.skip_days)
        a200 = stock_bot.sma(c, scfg.sma_days)
        momentum.append({"symbol": s, "momentum_pct": _f(m * 100, 2) if m is not None else None,
                         "above_sma200": bool(c and a200 and c[-1] >= a200),
                         "last": _f(c[-1], 2) if c else None, "target": s in held})
    momentum.sort(key=lambda r: r["momentum_pct"] if r["momentum_pct"] is not None else -1e9,
                  reverse=True)

    trends = {s: trend_of(closes.get(s, [])) for s in watch}
    opt = OptionHistoricalDataClient(*keys)
    screener = []
    for u in watch:
        spot = (trends.get(u) or {}).get("last")
        if not spot:
            continue
        try:
            chain = opt.get_option_chain(OptionChainRequest(
                underlying_symbol=u, feed=OptionsFeed.INDICATIVE,
                expiration_date_gte=today, expiration_date_lte=today + dt.timedelta(days=max_dte),
                strike_price_gte=spot * (1 - band), strike_price_lte=spot * (1 + band)))
        except Exception as e:
            errors.append(f"option chain {u}: {e}")
            continue
        rows = []
        for sym, snap in chain.items():
            occ = options_bot.parse_occ(sym)
            q = snap.latest_quote
            if not occ or not q:
                continue
            bid, ask = float(q.bid_price or 0), float(q.ask_price or 0)
            if ask <= 0:
                continue
            mid = (bid + ask) / 2 if bid > 0 else ask
            _, exp, cp, strike = occ
            g = snap.greeks
            kind = "call" if cp == "C" else "put"
            be = strike + ask if kind == "call" else strike - ask
            r = {"symbol": sym, "underlying": u, "type": kind, "strike": _f(strike, 2),
                 "expiry": exp.isoformat(), "dte": (exp - today).days, "spot": spot,
                 "bid": _f(bid, 2), "ask": _f(ask, 2), "mid": _f(mid, 3),
                 "cost": _f(ask * 100, 2),
                 "spread_pct": _f((ask - bid) / mid * 100, 1) if bid > 0 else None,
                 "iv": _f(snap.implied_volatility * 100, 1) if snap.implied_volatility else None,
                 "delta": _f(g.delta, 3) if g else None, "theta": _f(g.theta, 4) if g else None,
                 "gamma": _f(g.gamma, 4) if g else None,
                 "moneyness_pct": _f((strike / spot - 1) * 100, 2),
                 "breakeven": _f(be, 2), "breakeven_move_pct": _f(abs(be / spot - 1) * 100, 2)}
            r["score"], r["why"] = score_contract(r, trends.get(u))
            rows.append(r)
        rows.sort(key=lambda r: r["score"], reverse=True)
        screener += rows[:per_symbol]

    wins = [t for t in trips if (t["pnl"] or 0) > 0]
    return {
        "schema": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "market_open": bool(clock.is_open), "next_open": _ts(clock.next_open),
        "next_close": _ts(clock.next_close), "mode": "live" if live else scfg.mode,
        "bots": {"stock_budget": dcfg.get("live_stock_budget", 0) if live else scfg.max_capital, "options_budget": ocfg.get("budget"),
                 "kill_switch": stock_bot.kill_switch_on(scfg, Path(cfg_path).resolve().parent),
                 "regime": diag.get("regime"), "momentum_targets": held,
                 "options_rules": {k: ocfg.get(k) for k in
                                   ("underlying", "min_premium", "max_premium",
                                    "profit_target_pct", "stop_loss_pct")}},
        "account": account,
        "summary": {"round_trips": len(trips), "wins": len(wins),
                    "win_rate": _f(len(wins) / len(trips) * 100, 1) if trips else None,
                    "realized_pnl": _f(sum(t["pnl"] or 0 for t in trips), 2),
                    "best": max((t["pnl"] for t in trips), default=None),
                    "worst": min((t["pnl"] for t in trips), default=None)},
        "equity_curve": [{"date": r["date"], "equity": r["equity"]} for r in daily_pnl],
        "intraday": intraday, "daily_pnl": daily_pnl, "positions": positions,
        "orders": orders, "fills": fills[:1000], "round_trips": trips,
        "momentum": momentum, "trends": trends, "screener": screener,
        "screener_note": "Rule-based screens on delayed indicative quotes. Not advice.",
        "errors": errors,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    ap.add_argument("--out", default="dashboard/data.json")
    ap.add_argument("--live", action="store_true", help="read the real-money account")
    ap.add_argument("--no-market", action="store_true", help="skip screener, momentum, trends")
    args = ap.parse_args(argv)
    out = export(args.config, live=args.live, market=not args.no_market)
    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, separators=(",", ":"), default=str, allow_nan=False))
    print(f"wrote {p} ({p.stat().st_size // 1024} KB): {len(out['daily_pnl'])} days, "
          f"{len(out['positions'])} positions, {len(out['orders'])} orders, "
          f"{len(out['screener'])} screened contracts, {len(out['errors'])} errors")
    for e in out["errors"]:
        print("warning:", e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
