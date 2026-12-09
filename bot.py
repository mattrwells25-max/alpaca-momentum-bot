"""Momentum stock bot for Alpaca, with guardrails. Paper trading by default.

Strategy (rebalances once a week, risk checks every weekday):
  * Score each stock in the universe by 12-1 month momentum: the return over the
    last ~12 months, skipping the most recent month.
  * Only stocks trading above their 200-day average qualify.
  * Market filter: if SPY is below its 200-day average, hold cash.
  * Hold the top N qualifying stocks, equal weight.

Guardrails:
  * Paper only unless mode is 'live' AND env ALPACA_ALLOW_LIVE=I_UNDERSTAND.
  * Kill switch (config, env BOT_KILL_SWITCH=1, or a KILL_SWITCH file): cancels
    open orders and trades nothing; optionally sells everything.
  * Daily loss limit: no new buys on a day the bot's holdings are down X%.
  * Per-stock stop-loss: sell any position down X% from its cost.
  * Max position size and a cap on how much capital the bot manages.
  * Equity floor: if the account falls below it, sell everything and stop.
  * Never uses margin, never shorts, max orders per run.

Run:  python bot.py [--config config.yaml] [--dry-run] [--force-rebalance]
Keys come from env vars ALPACA_API_KEY and ALPACA_SECRET_KEY. Never commit them.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import yaml


# ---------------------------------------------------------------- config ---

@dataclass
class Config:
    mode: str
    kill_switch: bool
    kill_switch_liquidate: bool
    universe: list[str]
    regime_symbol: str
    top_n: int
    lookback_days: int        # trading days in the momentum window (~252 = 12 months)
    skip_days: int            # most recent trading days to skip (~21 = 1 month)
    sma_days: int
    rebalance_weekday: int    # 0 = Monday
    max_capital: float
    max_position_pct: float
    daily_loss_limit_pct: float
    stop_loss_pct: float
    equity_floor: float
    max_orders_per_run: int
    min_order: float = 1.0

    @staticmethod
    def load(path: str | Path) -> "Config":
        raw = yaml.safe_load(Path(path).read_text())
        s, g = raw["strategy"], raw["guardrails"]
        cfg = Config(
            mode=raw.get("mode", "paper"),
            kill_switch=bool(raw.get("kill_switch", False)),
            kill_switch_liquidate=bool(raw.get("kill_switch_liquidate", False)),
            universe=[x.upper() for x in s["universe"]],
            regime_symbol=s.get("regime_symbol", "SPY").upper(),
            top_n=int(s["top_n"]),
            lookback_days=int(s.get("lookback_days", 252)),
            skip_days=int(s.get("skip_days", 21)),
            sma_days=int(s.get("sma_days", 200)),
            rebalance_weekday=int(s.get("rebalance_weekday", 0)),
            max_capital=float(g["max_capital"]),
            max_position_pct=float(g["max_position_pct"]),
            daily_loss_limit_pct=float(g["daily_loss_limit_pct"]),
            stop_loss_pct=float(g["stop_loss_pct"]),
            equity_floor=float(g["equity_floor"]),
            max_orders_per_run=int(g["max_orders_per_run"]),
            min_order=float(g.get("min_order", 1.0)),
        )
        if cfg.mode not in ("paper", "live"):
            raise ValueError("mode must be 'paper' or 'live'")
        if 100 / cfg.top_n > cfg.max_position_pct:
            raise ValueError("top_n is too small for max_position_pct")
        if cfg.lookback_days <= cfg.skip_days:
            raise ValueError("lookback_days must exceed skip_days")
        return cfg


# ---------------------------------------------------------------- signals --

def sma(closes: list[float], n: int) -> float | None:
    return sum(closes[-n:]) / n if len(closes) >= n else None


def momentum(closes: list[float], lookback: int, skip: int) -> float | None:
    if len(closes) < lookback + 1:
        return None
    start, end = closes[-(lookback + 1)], closes[-(skip + 1)]
    return end / start - 1 if start > 0 else None


def pick_targets(cfg: Config, bars: dict[str, list[float]]) -> tuple[list[str], dict]:
    """Return (symbols to hold, diagnostics). Empty list means hold cash."""
    spy = bars.get(cfg.regime_symbol, [])
    spy_sma = sma(spy, cfg.sma_days)
    if spy_sma is None:
        return [], {"regime": "unknown (not enough data)"}
    if spy[-1] < spy_sma:
        return [], {"regime": f"risk-off: {cfg.regime_symbol} below its {cfg.sma_days}-day average"}
    scored = {}
    for sym in cfg.universe:
        c = bars.get(sym, [])
        m, a = momentum(c, cfg.lookback_days, cfg.skip_days), sma(c, cfg.sma_days)
        if m is None or a is None or c[-1] < a or m <= 0:
            continue
        scored[sym] = m
    ranked = sorted(scored, key=scored.get, reverse=True)[: cfg.top_n]
    return ranked, {"regime": "risk-on", "scores": {s: round(scored[s], 4) for s in ranked}}


# ---------------------------------------------------------------- decide ---

def decide(cfg: Config, *, today: dt.date, kill: bool, market_open: bool,
           account: dict, positions: dict[str, dict], targets: list[str] | None,
           force_rebalance: bool = False) -> dict:
    """Pure decision function: no network calls.

    account:   {"equity", "last_equity", "cash", "blocked"}
    positions: symbol -> {"market_value", "cost_basis", "plpc", "intraday_pl"}  (plpc = -0.12 for -12%)
    targets:   stocks to hold (from pick_targets), or None if not a rebalance day.
    Returns {"action", "reasons", "sells": [symbols], "buys": {symbol: dollars}}.
    """
    out = {"action": "none", "reasons": [], "sells": [], "buys": {}}
    if kill:
        out["action"] = "halt"
        out["reasons"].append("kill switch is on")
        if cfg.kill_switch_liquidate:
            out["sells"] = sorted(positions)
        return out
    if account["blocked"]:
        out.update(action="halt", reasons=["account is blocked from trading"])
        return out
    if not market_open:
        out.update(action="skip", reasons=["market is closed"])
        return out
    if account["equity"] < cfg.equity_floor:
        out.update(action="halt", sells=sorted(positions),
                   reasons=[f"equity ${account['equity']:,.2f} is below the floor "
                            f"${cfg.equity_floor:,.2f}: selling everything"])
        return out

    sells: set[str] = set()
    # Stop-losses run every day.
    for sym, p in positions.items():
        if p["plpc"] <= -cfg.stop_loss_pct / 100:
            sells.add(sym)
            out["reasons"].append(f"stop-loss: {sym} is down {-p['plpc']*100:.1f}%")

    # Daily loss is measured on the bot's own holdings, so it works even when the
    # account holds far more cash than the bot manages.
    eq = account["equity"]
    held = sum(p["market_value"] for p in positions.values())
    today_pl = sum(p.get("intraday_pl", 0.0) for p in positions.values())
    start_value = held - today_pl
    drop_pct = -today_pl / start_value * 100 if start_value > 0 else 0.0
    loss_limit_hit = drop_pct >= cfg.daily_loss_limit_pct
    if loss_limit_hit:
        out["reasons"].append(f"daily loss limit hit (down {drop_pct:.2f}%): no buys today")

    rebalance = targets is not None and (force_rebalance or today.weekday() == cfg.rebalance_weekday)
    buys: dict[str, float] = {}
    if rebalance:
        tset = set(targets)
        for sym in positions:
            if sym not in tset:
                sells.add(sym)
                out["reasons"].append(f"rebalance: {sym} dropped out of the top {cfg.top_n}")
        if not loss_limit_hit:
            capital = min(eq, cfg.max_capital)
            per = capital * min(1 / cfg.top_n, cfg.max_position_pct / 100)
            # Cash after sells; positions stopped out today are not re-bought.
            cash = account["cash"] + sum(positions[s]["market_value"] for s in sells)
            managed = sum(p["market_value"] for s, p in positions.items() if s not in sells)
            room = max(0.0, cfg.max_capital - managed)
            budget = min(cash, room)
            for sym in targets:
                if sym in sells:
                    continue
                have = positions.get(sym, {}).get("market_value", 0.0)
                gap = per - have
                if gap < max(cfg.min_order, 0.05 * per):  # skip tiny top-ups
                    continue
                amt = int(min(gap, budget) * 100) / 100
                if amt < cfg.min_order:
                    break
                buys[sym] = amt
                budget -= amt
        if not targets:
            out["reasons"].append("no stocks qualify: holding cash")

    # Cap order count: sells (risk-reducing) first, then buys.
    sell_list = sorted(sells)[: cfg.max_orders_per_run]
    left = cfg.max_orders_per_run - len(sell_list)
    buys = dict(list(buys.items())[: max(0, left)])
    out.update(sells=sell_list, buys=buys,
               action="trade" if (sell_list or buys) else "none")
    if out["action"] == "none" and not out["reasons"]:
        out["reasons"].append("nothing to do" + ("" if rebalance else " (not a rebalance day)"))
    return out


# ---------------------------------------------------------------- broker ---

def kill_switch_on(cfg: Config, root: Path) -> bool:
    env = os.environ.get("BOT_KILL_SWITCH", "").strip().lower() in ("1", "true", "yes", "on")
    return cfg.kill_switch or env or (root / "KILL_SWITCH").exists()


def keys() -> tuple[str, str]:
    k, s = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
    if not k or not s:
        sys.exit("ALPACA_API_KEY and ALPACA_SECRET_KEY must be set")
    return k, s


def make_client(cfg: Config):
    from alpaca.trading.client import TradingClient
    if cfg.mode == "live" and os.environ.get("ALPACA_ALLOW_LIVE") != "I_UNDERSTAND":
        sys.exit("Refusing to trade real money: mode is 'live' but ALPACA_ALLOW_LIVE is not set.")
    return TradingClient(*keys(), paper=(cfg.mode == "paper"))


def fetch_closes(cfg: Config, today: dt.date) -> dict[str, list[float]]:
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    data = StockHistoricalDataClient(*keys())
    days = int(max(cfg.lookback_days, cfg.sma_days) * 1.5) + 30
    req = StockBarsRequest(symbol_or_symbols=cfg.universe + [cfg.regime_symbol],
                           timeframe=TimeFrame.Day,
                           start=dt.datetime.combine(today - dt.timedelta(days=days), dt.time()),
                           adjustment=Adjustment.ALL, feed=DataFeed.IEX)
    bars = data.get_stock_bars(req).data
    return {s: [float(b.close) for b in v] for s, v in bars.items()}


def read_broker(client):
    a = client.get_account()
    account = {"equity": float(a.equity), "last_equity": float(a.last_equity),
               "cash": float(a.cash), "blocked": bool(a.trading_blocked or a.account_blocked)}
    # Only stocks: the options bot manages its own positions.
    positions = {p.symbol: {"market_value": float(p.market_value),
                            "cost_basis": float(p.cost_basis),
                            "plpc": float(p.unrealized_plpc),
                            "intraday_pl": float(p.unrealized_intraday_pl or 0)}
                 for p in client.get_all_positions()
                 if str(getattr(p.asset_class, "value", p.asset_class)) == "us_equity"}
    return account, positions, bool(client.get_clock().is_open)


def execute(client, sells: list[str], buys: dict[str, float], today: dt.date) -> list[dict]:
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    results, sell_ids = [], []
    for sym in sells:
        try:
            o = client.close_position(sym)
            sell_ids.append(o.id)
            results.append({"side": "sell", "symbol": sym, "id": str(o.id)})
        except Exception as e:
            results.append({"side": "sell", "symbol": sym, "error": str(e)})
    # Wait (up to 60s) for sells to fill so their cash is there for the buys.
    deadline = time.time() + 60
    while sell_ids and time.time() < deadline:
        if all(str(client.get_order_by_id(i).status).endswith(("filled", "FILLED")) for i in sell_ids):
            break
        time.sleep(3)
    for sym, amt in buys.items():
        try:
            # client_order_id makes a same-day re-run fail instead of double-buying.
            o = client.submit_order(MarketOrderRequest(
                symbol=sym, notional=amt, side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
                client_order_id=f"mom-{today.isoformat()}-{sym}"))
            results.append({"side": "buy", "symbol": sym, "notional": amt, "id": str(o.id)})
        except Exception as e:
            results.append({"side": "buy", "symbol": sym, "notional": amt, "error": str(e)})
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    ap.add_argument("--dry-run", action="store_true", help="decide but place no orders")
    ap.add_argument("--force-rebalance", action="store_true", help="rebalance even if not the rebalance day")
    args = ap.parse_args(argv)

    cfg = Config.load(args.config)
    root = Path(args.config).resolve().parent
    today = dt.datetime.now(dt.timezone.utc).date()
    client = make_client(cfg)

    kill = kill_switch_on(cfg, root)
    if kill and not args.dry_run:
        client.cancel_orders()
    account, positions, market_open = read_broker(client)

    targets, diag = None, {}
    if not kill and (args.force_rebalance or today.weekday() == cfg.rebalance_weekday):
        targets, diag = pick_targets(cfg, fetch_closes(cfg, today))

    # A dry run places no orders, so let it preview decisions outside market hours.
    d = decide(cfg, today=today, kill=kill, market_open=market_open or args.dry_run, account=account,
               positions=positions, targets=targets, force_rebalance=args.force_rebalance)
    out = {"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "mode": cfg.mode, "dry_run": args.dry_run, "market_open": market_open,
           "account": account,
           "positions": positions, "signals": diag, **d}
    if (d["sells"] or d["buys"]) and not args.dry_run:
        out["orders"] = execute(client, d["sells"], d["buys"], today)
    print(json.dumps(out, indent=2, default=str))
    return 1 if any("error" in o for o in out.get("orders", [])) else 0


if __name__ == "__main__":
    sys.exit(main())
