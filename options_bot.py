"""Same-day (0DTE) SPY call bot for Alpaca, with guardrails. Paper trading by default.

Runs every ~15 minutes during market hours. On each run it does at most one of:
  * Close everything if the market closes within `close_before_close_min` minutes.
  * Cancel a buy order that hasn't filled after `cancel_unfilled_after_min`.
  * Stop-loss: sell the call if its bid falls `stop_loss_pct` below the entry price.
  * Place the profit-target sell (a limit order at entry + `profit_target_pct`).
  * Enter: once a day, in the entry window, if SPY is above both today's open and
    yesterday's close, buy ONE out-of-the-money call expiring today whose ask is
    between `min_premium` and `max_premium`. If SPY is below both (and puts are
    enabled), buy ONE out-of-the-money put instead.

With --loop it keeps running every --interval seconds until the day's work is done,
so exits don't depend on GitHub's scheduler.

Guardrails: one contract, one trade a day, buys only (never writes options), never
held into the close, and it stops trading options once its own budget
(`budget` + realized option P&L) can't cover a contract. Same live-money lock and
kill switch as bot.py.

Run:  python options_bot.py [--config config.yaml] [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

import bot as stock_bot

OCC = re.compile(r"^([A-Z.]{1,6})(\d{6})([CP])(\d{8})$")


def parse_occ(symbol: str):
    """'SPY261209C00690000' -> ('SPY', date(2026,12,9), 'C', 690.0), or None."""
    m = OCC.match(symbol)
    if not m:
        return None
    root, ymd, cp, strike = m.groups()
    return root, dt.datetime.strptime(ymd, "%y%m%d").date(), cp, int(strike) / 1000


def is_option(symbol: str) -> bool:
    return parse_occ(symbol) is not None


@dataclass
class OptConfig:
    enabled: bool
    puts_enabled: bool
    budget: float
    underlying: str
    max_premium: float
    min_premium: float
    max_spread_pct: float
    max_otm_pct: float
    entry_after_open_min: int
    entry_until_open_min: int
    profit_target_pct: float
    stop_loss_pct: float
    close_before_close_min: int
    cancel_unfilled_after_min: int
    mode: str = "paper"   # options can go live on their own; the stock half stays paper
    compound: bool = False
    risk_per_trade_pct: float = 60.0
    max_premium_cap: float = 1.00

    @staticmethod
    def load(path) -> "OptConfig":
        o = yaml.safe_load(Path(path).read_text())["options"]
        c = OptConfig(
            enabled=bool(o.get("enabled", True)), puts_enabled=bool(o.get("puts_enabled", False)),
            budget=float(o["budget"]),
            underlying=o.get("underlying", "SPY").upper(),
            max_premium=float(o["max_premium"]), min_premium=float(o.get("min_premium", 0.05)),
            max_spread_pct=float(o.get("max_spread_pct", 40)),
            max_otm_pct=float(o.get("max_otm_pct", 2)),
            entry_after_open_min=int(o.get("entry_after_open_min", 30)),
            entry_until_open_min=int(o.get("entry_until_open_min", 150)),
            profit_target_pct=float(o["profit_target_pct"]),
            stop_loss_pct=float(o["stop_loss_pct"]),
            close_before_close_min=int(o.get("close_before_close_min", 30)),
            cancel_unfilled_after_min=int(o.get("cancel_unfilled_after_min", 15)),
            mode=str(o.get("mode", "paper")),
            compound=bool(o.get("compound", False)),
            risk_per_trade_pct=float(o.get("risk_per_trade_pct", 60)),
            max_premium_cap=float(o.get("max_premium_cap", 1.00)),
        )
        if c.mode not in ("paper", "live"):
            raise ValueError("options.mode must be 'paper' or 'live'")
        if c.max_premium * 100 > c.budget:
            raise ValueError("options budget can't cover one contract at max_premium")
        return c


# ---------------------------------------------------------------- logic ----

def market_signal(c: OptConfig, spot: float, day_open: float, prev_close: float) -> str | None:
    """"call" if SPY is above today's open and yesterday's close, "put" if below both."""
    if spot > day_open and spot > prev_close:
        return "call"
    if c.puts_enabled and spot < day_open and spot < prev_close:
        return "put"
    return None


def effective_max_premium(c: OptConfig, bankroll: float) -> float:
    """With compounding, the most we'll pay per contract grows and shrinks with the
    bankroll: risk_per_trade_pct of it, never above max_premium_cap. Without it,
    it's the fixed max_premium."""
    if not c.compound:
        return c.max_premium
    by_bankroll = int(max(0.0, bankroll) * c.risk_per_trade_pct / 100) / 100  # dollars -> per-share, floored
    return round(min(c.max_premium_cap, by_bankroll), 2)


def pick_contract(c: OptConfig, spot: float, quotes: dict[str, tuple[float, float]],
                  today: dt.date, cp: str = "C") -> tuple[str, float] | None:
    """quotes: OCC symbol -> (bid, ask). Returns (symbol, ask) or None.

    Picks the out-of-the-money call (cp="C") or put (cp="P") expiring today with the
    highest ask still within the premium range: the closest to the money we can afford.
    """
    best = None
    for sym, (bid, ask) in quotes.items():
        p = parse_occ(sym)
        if not p or p[0] != c.underlying or p[1] != today or p[2] != cp:
            continue
        strike, band = p[3], c.max_otm_pct / 100
        if cp == "C" and not (spot < strike <= spot * (1 + band)):
            continue
        if cp == "P" and not (spot * (1 - band) <= strike < spot):
            continue
        if not (c.min_premium <= ask <= c.max_premium) or bid <= 0:
            continue
        if (ask - bid) / ask * 100 > c.max_spread_pct:
            continue
        if best is None or ask > best[1]:
            best = (sym, ask)
    return best


def implied_odds(quotes: dict[str, tuple[float, float]], symbol: str) -> float | None:
    """Market-implied chance (0-100) that this option finishes in the money today.

    Breeden-Litzenberger (1978), the method in NY Fed Staff Report 677: the price
    difference between two neighbouring strikes, divided by the gap between them, is
    the risk-neutral probability the underlying finishes past them. Uses quote mids.
    Calls: (C(K) - C(K_next_up)) / gap.  Puts: (P(K) - P(K_next_down)) / gap.
    """
    me = parse_occ(symbol)
    if not me or symbol not in quotes:
        return None
    und, exp, cp, k = me
    mids = {}
    for sym, (bid, ask) in quotes.items():
        o = parse_occ(sym)
        if o and o[0] == und and o[1] == exp and o[2] == cp and ask > 0:
            mids[o[3]] = (bid + ask) / 2
    if cp == "C":
        nxt = [x for x in mids if x > k]
        if not nxt:
            return None
        k2 = min(nxt)
        prob = (mids[k] - mids[k2]) / (k2 - k)
    else:
        nxt = [x for x in mids if x < k]
        if not nxt:
            return None
        k2 = max(nxt)
        prob = (mids[k] - mids[k2]) / (k - k2)
    return round(min(1.0, max(0.0, prob)) * 100, 1)


def decide_options(c: OptConfig, *, kill: bool, market_open: bool, mins_since_open: float,
                   mins_to_close: float, position: dict | None, open_orders: list[dict],
                   entered_today: bool, bankroll: float, signal: str | None,
                   contract: tuple[str, float] | None) -> dict:
    """Pure decision. signal: "call", "put" or None.
    position: {"symbol","qty","entry","bid"}; open_orders: [{"id","side","age_min"}].
    Returns {"action", "reason", ...details}."""
    if not market_open:
        return {"action": "none", "reason": "market is closed"}
    buys = [o for o in open_orders if o["side"] == "buy"]
    sells = [o for o in open_orders if o["side"] == "sell"]

    if kill or not c.enabled or mins_to_close <= c.close_before_close_min:
        why = ("kill switch is on" if kill else "options are disabled" if not c.enabled
               else f"market closes in {mins_to_close:.0f} min")
        if position or open_orders:
            return {"action": "exit_all", "reason": why + ": closing out",
                    "cancel": [o["id"] for o in open_orders]}
        return {"action": "none", "reason": why}

    if buys and buys[0]["age_min"] >= c.cancel_unfilled_after_min:
        return {"action": "cancel", "reason": "buy order didn't fill in time",
                "cancel": [o["id"] for o in buys]}

    if position:
        stop = position["entry"] * (1 - c.stop_loss_pct / 100)
        if position["bid"] <= stop:
            return {"action": "stop", "reason": f"bid ${position['bid']:.2f} hit stop ${stop:.2f}",
                    "cancel": [o["id"] for o in sells], "symbol": position["symbol"]}
        if not sells:
            target = round(position["entry"] * (1 + c.profit_target_pct / 100) + 1e-9, 2)
            return {"action": "place_target", "reason": f"profit target ${target:.2f}",
                    "symbol": position["symbol"], "qty": position["qty"], "limit": target}
        return {"action": "hold", "reason": "waiting for target, stop or close"}

    if buys:
        return {"action": "hold", "reason": "buy order pending"}
    if entered_today:
        return {"action": "none", "reason": "already traded today"}
    if not (c.entry_after_open_min <= mins_since_open <= c.entry_until_open_min):
        return {"action": "none", "reason": "outside the entry window"}
    if not signal:
        return {"action": "none", "reason": f"no signal: {c.underlying} isn't clearly up or down on the day"}
    if contract is None:
        return {"action": "none", "reason": f"no {signal} expiring today between ${c.min_premium} and ${c.max_premium}"}
    sym, ask = contract
    if ask * 100 > bankroll:
        return {"action": "none", "reason": f"options budget left (${bankroll:.2f}) can't cover a contract"}
    return {"action": "buy", "reason": f"buying 1 {sym} at ${ask:.2f}", "symbol": sym, "limit": ask}


def option_pnl(fills: list[dict], today: dt.date) -> dict:
    """Summarise round trips from Alpaca FILL activities for option symbols."""
    by_sym: dict[str, dict] = {}
    for f in fills:
        sym = f["symbol"]
        if not is_option(sym):
            continue
        r = by_sym.setdefault(sym, {"bought": 0.0, "sold": 0.0, "qb": 0.0, "qs": 0.0,
                                    "date": str(f.get("transaction_time", ""))[:10]})
        amt = float(f["qty"]) * float(f["price"]) * 100
        if f["side"] == "buy":
            r["bought"] += amt; r["qb"] += float(f["qty"])
        else:
            r["sold"] += amt; r["qs"] += float(f["qty"])
    trades = []
    for sym, r in sorted(by_sym.items(), key=lambda kv: kv[1]["date"]):
        closed = r["qs"] >= r["qb"]
        expired = not closed and parse_occ(sym)[1] < today
        if closed or expired:  # expired unsold = total loss
            trades.append({"date": r["date"], "symbol": sym, "cost": round(r["bought"], 2),
                           "proceeds": round(r["sold"], 2), "pnl": round(r["sold"] - r["bought"], 2)})
    open_cost = sum(r["bought"] - r["sold"] for s, r in by_sym.items()
                    if r["qs"] < r["qb"] and parse_occ(s)[1] >= today)

    def stats(ts):
        wins = [t for t in ts if t["pnl"] > 0]
        return {"trades": len(ts), "wins": len(wins),
                "win_rate": round(len(wins) / len(ts) * 100, 1) if ts else None,
                "realized_pnl": round(sum(t["pnl"] for t in ts), 2),
                "best": max((t["pnl"] for t in ts), default=None),
                "worst": min((t["pnl"] for t in ts), default=None)}

    for t in trades:
        t["type"] = "call" if parse_occ(t["symbol"])[2] == "C" else "put"
    return {**stats(trades), "open_cost": round(open_cost, 2),
            "calls": stats([t for t in trades if t["type"] == "call"]),
            "puts": stats([t for t in trades if t["type"] == "put"]),
            "history": trades[-20:]}


# ---------------------------------------------------------------- broker ---

def make_opt_client(c: OptConfig):
    """Trading client for the options half. Live needs options.mode: live, the
    LIVE_ALPACA_* secrets, and repo variable ALPACA_ALLOW_LIVE=I_UNDERSTAND.
    Market data always uses the paper keys."""
    import os
    from alpaca.trading.client import TradingClient
    if c.mode == "paper":
        return TradingClient(*stock_bot.keys(), paper=True)
    if os.environ.get("ALPACA_ALLOW_LIVE") != "I_UNDERSTAND":
        sys.exit("Refusing to trade real money: options.mode is 'live' but ALPACA_ALLOW_LIVE is not set.")
    k, s_ = os.environ.get("LIVE_ALPACA_API_KEY"), os.environ.get("LIVE_ALPACA_SECRET_KEY")
    if not k or not s_:
        sys.exit("options.mode is 'live' but LIVE_ALPACA_API_KEY / LIVE_ALPACA_SECRET_KEY are not set")
    return TradingClient(k, s_, paper=False)


def fetch_fills(client) -> list[dict]:
    out, token = [], None
    for _ in range(20):
        params = {"page_size": 100, "direction": "desc"}
        if token:
            params["page_token"] = token
        page = client.get("/account/activities/FILL", params) or []
        out += page
        if len(page) < 100:
            break
        token = page[-1]["id"]
    return out


def step(client, c: OptConfig, scfg, kill: bool, dry_run: bool) -> tuple[dict, bool]:
    """One pass: read state, decide, act. Returns (log record, done_for_today)."""
    from alpaca.data.enums import DataFeed, OptionsFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.historical.option import OptionHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest, StockSnapshotRequest
    from alpaca.trading.enums import ContractType, OrderSide, QueryOrderStatus, TimeInForce
    from alpaca.trading.requests import GetOrdersRequest, LimitOrderRequest, MarketOrderRequest

    clock = client.get_clock()
    now = clock.timestamp
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    pnl = option_pnl(fetch_fills(client), today)
    bankroll = c.budget + pnl["realized_pnl"] - pnl["open_cost"]
    c = replace(c, max_premium=effective_max_premium(c, bankroll))
    mins_to_close = (clock.next_close - now).total_seconds() / 60
    # Regular session is 6.5h (390 min); early-close days just shorten the end.
    mins_since_open = 390 - mins_to_close if clock.is_open else -1

    pos = None
    for p in client.get_all_positions():
        if is_option(p.symbol) and float(p.qty) > 0:
            pos = {"symbol": p.symbol, "qty": int(float(p.qty)),
                   "entry": float(p.avg_entry_price), "bid": float(p.current_price)}
    orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=50))
    open_orders = [{"id": str(o.id), "side": str(o.side.value),
                    "age_min": (now - o.submitted_at).total_seconds() / 60}
                   for o in orders if is_option(o.symbol)]
    day_orders = client.get_orders(GetOrdersRequest(
        status=QueryOrderStatus.ALL, limit=50,
        after=dt.datetime.combine(today, dt.time(), tzinfo=dt.timezone.utc)))
    # One attempt a day: a buy that was cancelled unfilled still counts, so the bot
    # never chases the move later at a worse price.
    entered_today = any((o.client_order_id or "").startswith(f"opt-buy-{today}") for o in day_orders)

    keys = stock_bot.keys()
    signal, contract, spot = None, None, None
    in_window = c.entry_after_open_min <= mins_since_open <= c.entry_until_open_min
    if clock.is_open and pos is None and not entered_today and in_window and not kill:
        snap = StockHistoricalDataClient(*keys).get_stock_snapshot(
            StockSnapshotRequest(symbol_or_symbols=c.underlying, feed=DataFeed.IEX))[c.underlying]
        spot = float(snap.latest_trade.price)
        signal = market_signal(c, spot, float(snap.daily_bar.open), float(snap.previous_daily_bar.close))
        if signal:
            band = c.max_otm_pct / 100
            lo, hi = (spot, spot * (1 + band)) if signal == "call" else (spot * (1 - band), spot)
            chain = OptionHistoricalDataClient(*keys).get_option_chain(OptionChainRequest(
                underlying_symbol=c.underlying, expiration_date=today,
                type=ContractType.CALL if signal == "call" else ContractType.PUT,
                strike_price_gte=lo, strike_price_lte=hi, feed=OptionsFeed.INDICATIVE))
            quotes = {s: (float(q.latest_quote.bid_price), float(q.latest_quote.ask_price))
                      for s, q in chain.items() if q.latest_quote}
            contract = pick_contract(c, spot, quotes, today, "C" if signal == "call" else "P")
    if pos:  # use a live bid for the stop check
        try:
            p = parse_occ(pos["symbol"])
            q = OptionHistoricalDataClient(*keys).get_option_chain(OptionChainRequest(
                underlying_symbol=c.underlying, feed=OptionsFeed.INDICATIVE, expiration_date=p[1],
                strike_price_gte=p[3], strike_price_lte=p[3]))
            if pos["symbol"] in q and q[pos["symbol"]].latest_quote:
                pos["bid"] = float(q[pos["symbol"]].latest_quote.bid_price)
        except Exception:
            pass

    d = decide_options(c, kill=kill, market_open=clock.is_open, mins_since_open=mins_since_open,
                       mins_to_close=mins_to_close, position=pos, open_orders=open_orders,
                       entered_today=entered_today, bankroll=bankroll, signal=signal,
                       contract=contract)
    if d["action"] == "buy" and contract:  # log only: what the option market says our odds are
        d["implied_odds_pct"] = implied_odds(quotes, contract[0])
    out = {"time": now.isoformat(timespec="seconds"), "mode": c.mode, "dry_run": dry_run,
           "spot": spot, "signal": signal, "position": pos, "bankroll_left": round(bankroll, 2),
           "max_premium_today": c.max_premium,
           "decision": d, "options_report": {k: v for k, v in pnl.items() if k != "history"}}

    if not dry_run:
        try:
            for oid in d.get("cancel", []):
                client.cancel_order_by_id(oid)
            if d.get("cancel"):
                time.sleep(3)  # let cancels land so the contract isn't still reserved
            if d["action"] in ("exit_all", "stop") and pos:
                o = client.submit_order(MarketOrderRequest(symbol=pos["symbol"], qty=pos["qty"],
                                        side=OrderSide.SELL, time_in_force=TimeInForce.DAY))
                out["order"] = str(o.id)
            elif d["action"] == "place_target":
                o = client.submit_order(LimitOrderRequest(symbol=d["symbol"], qty=d["qty"],
                                        side=OrderSide.SELL, time_in_force=TimeInForce.DAY,
                                        limit_price=d["limit"]))
                out["order"] = str(o.id)
            elif d["action"] == "buy":
                o = client.submit_order(LimitOrderRequest(symbol=d["symbol"], qty=1,
                                        side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
                                        limit_price=d["limit"],
                                        client_order_id=f"opt-buy-{today}-{now:%H%M%S}"))
                out["order"] = str(o.id)
        except Exception as e:
            out["error"] = str(e)

    acting = d["action"] not in ("none",)
    flat = pos is None and not open_orders and not acting
    done = (not clock.is_open
            or mins_to_close <= c.close_before_close_min and flat
            or flat and (kill or entered_today or mins_since_open > c.entry_until_open_min))
    return out, done


def shadow_pass(client, c: OptConfig, variants, states, realized_pnl: float) -> tuple[list[str], bool, dt.date]:
    """Run every shadow variant one step on fresh market data. Returns (notes, all_done, today)."""
    import shadow
    from alpaca.data.enums import DataFeed, OptionsFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.historical.option import OptionHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest, StockSnapshotRequest

    clock = client.get_clock()
    today = clock.timestamp.astimezone(ZoneInfo("America/New_York")).date()
    if not clock.is_open:
        return [], True, today
    mins_to_close = (clock.next_close - clock.timestamp).total_seconds() / 60
    mins_since_open = 390 - mins_to_close
    keys = stock_bot.keys()
    snap = StockHistoricalDataClient(*keys).get_stock_snapshot(
        StockSnapshotRequest(symbol_or_symbols=c.underlying, feed=DataFeed.IEX))[c.underlying]
    spot = float(snap.latest_trade.price)
    signal = market_signal(c, spot, float(snap.daily_bar.open), float(snap.previous_daily_bar.close))
    chain = OptionHistoricalDataClient(*keys).get_option_chain(OptionChainRequest(
        underlying_symbol=c.underlying, expiration_date=today, feed=OptionsFeed.INDICATIVE,
        strike_price_gte=spot * 0.97, strike_price_lte=spot * 1.03))
    quotes = {s: (float(q.latest_quote.bid_price), float(q.latest_quote.ask_price))
              for s, q in chain.items() if q.latest_quote}
    base = replace(c, max_premium=effective_max_premium(c, c.budget + realized_pnl))
    notes = []
    for v in variants:
        n = shadow.sim_step(base, v, states[v.name], today=today, mins_since_open=mins_since_open,
                            mins_to_close=mins_to_close, spot=spot, signal=signal, quotes=quotes,
                            bias=os.environ.get("BOT_BIAS", "").strip().lower() or None)
        if n:
            notes.append(n)
    all_done = all(shadow.done(base, v, states[v.name], mins_since_open) for v in variants)
    return notes, all_done or mins_to_close <= c.close_before_close_min - 5, today


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report-only", action="store_true", help="print P&L and exit")
    ap.add_argument("--loop", action="store_true", help="repeat until today's work is done")
    ap.add_argument("--interval", type=int, default=120, help="seconds between loop passes")
    ap.add_argument("--max-minutes", type=int, default=350, help="hard stop for --loop")
    args = ap.parse_args(argv)

    scfg = stock_bot.Config.load(args.config)
    c = OptConfig.load(args.config)
    client = make_opt_client(c)  # enforces the live-money lock
    root = Path(args.config).resolve().parent

    if args.report_only:
        today = dt.datetime.now(ZoneInfo("America/New_York")).date()
        pnl = option_pnl(fetch_fills(client), today)
        level = getattr(client.get_account(), "options_trading_level", None)
        print(json.dumps({"options_trading_level": level, "options_report": pnl,
                          "bankroll_left": round(c.budget + pnl["realized_pnl"] - pnl["open_cost"], 2)},
                         indent=2, default=str))
        return 0

    import shadow
    raw = yaml.safe_load(Path(args.config).read_text())["options"].get("shadow_variants") or []
    variants = [shadow.Variant.from_dict(v) for v in raw] if args.loop and not args.dry_run else []
    states = {v.name: shadow.State() for v in variants}

    deadline = time.time() + args.max_minutes * 60
    errors, real_done, shadow_done, today = 0, False, not variants, None
    while True:
        kill = stock_bot.kill_switch_on(scfg, root)
        realized = 0.0
        if not real_done:
            try:
                out, real_done = step(client, c, scfg, kill, args.dry_run)
                realized = out.get("options_report", {}).get("realized_pnl", 0.0)
            except Exception as e:  # network blips shouldn't end the day's loop
                out = {"time": dt.datetime.now(dt.timezone.utc).isoformat(), "error": str(e)}
            errors += "error" in out
            print(json.dumps(out, default=str), flush=True)
        if variants and not shadow_done and not kill:
            try:
                notes, shadow_done, today = shadow_pass(client, c, variants, states, realized)
                for n in notes:
                    print(json.dumps({"shadow": n}), flush=True)
            except Exception as e:
                print(json.dumps({"shadow_error": str(e)}), flush=True)
        if not args.loop or args.dry_run or time.time() > deadline or (real_done and (shadow_done or kill)):
            break
        time.sleep(args.interval)

    if variants and today:
        result = {"date": str(today), "bias": os.environ.get("BOT_BIAS") or None, "variants": {
            v.name: {"rules": v.__dict__, "trades": states[v.name].trades,
                     "open_position": states[v.name].position} for v in variants}}
        Path(f"shadow-{today}.json").write_text(json.dumps(result, indent=2, default=str))
        print(json.dumps({"shadow_summary": {n: shadow.summary(st.trades) for n, st in states.items()}}))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
