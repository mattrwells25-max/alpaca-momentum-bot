"""Shadow testing: simulate alternative options rules next to the real bot.

Each variant sees the same live SPY price and same-day option quotes as the real
bot, every loop pass, and keeps its own pretend position. No orders are placed.
Entries fill at the ask and exits at the bid, except profit targets, which fill
at the target price (as the real bot's resting limit order would).

Results are written per day to shadow-YYYY-MM-DD.json so the weekly review can
compare each variant against the live rules before any change goes live.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, replace

import options_bot as ob


@dataclass
class Variant:
    name: str
    entry_after_open_min: int | None = None   # None = use the real bot's setting
    entry_until_open_min: int | None = None
    profit_target_pct: float | None = None    # None = use real; 0 = no fixed target
    stop_loss_pct: float | None = None
    trail_activate_pct: float | None = None   # start trailing once up this much
    trail_pct: float | None = None            # then sell if the bid falls this far below its peak
    time_stop_min: int | None = None          # sell if not up time_stop_gain_pct after this long
    time_stop_gain_pct: float = 10.0
    confirm_checks: int = 1                   # signal must hold this many passes in a row
    max_premium: float | None = None          # None = the real bot's (compounded) cap
    follow_bias: bool = False                 # only trade in the direction of the morning news read
    against_bias_confirm: int | None = None   # trade against the news read too, but only if the
                                              # move holds this many passes (price action wins)
    min_odds_pct: float | None = None         # skip contracts the option market itself gives less
                                              # than this % chance of finishing in the money

    @staticmethod
    def from_dict(d: dict) -> "Variant":
        return Variant(**d)


@dataclass
class State:
    position: dict | None = None   # {"symbol","entry","peak","since_min"}
    traded_today: bool = False
    streak_signal: str | None = None
    streak: int = 0
    trades: list = field(default_factory=list)


def _rules(c: ob.OptConfig, v: Variant) -> dict:
    return {
        "after": c.entry_after_open_min if v.entry_after_open_min is None else v.entry_after_open_min,
        "until": c.entry_until_open_min if v.entry_until_open_min is None else v.entry_until_open_min,
        "target": c.profit_target_pct if v.profit_target_pct is None else v.profit_target_pct,
        "stop": c.stop_loss_pct if v.stop_loss_pct is None else v.stop_loss_pct,
    }


def bias_allows(bias: str | None, signal: str | None) -> bool:
    """bias: "bullish", "bearish" or "neutral" from the pre-market news read."""
    return (bias == "bullish" and signal == "call") or (bias == "bearish" and signal == "put")


def sim_step(c: ob.OptConfig, v: Variant, s: State, *, today: dt.date, mins_since_open: float,
             mins_to_close: float, spot: float | None, signal: str | None,
             quotes: dict[str, tuple[float, float]], bias: str | None = None) -> str | None:
    """Advance one variant by one pass. Returns a short note when it trades."""
    r = _rules(c, v)
    if s.position:
        p = s.position
        q = quotes.get(p["symbol"])
        if q is None:
            return None
        bid = q[0]
        p["peak"] = max(p["peak"], bid)
        held = mins_since_open - p["since_min"]
        exit_px, why = None, None
        if mins_to_close <= c.close_before_close_min:
            exit_px, why = bid, "close-out"
        elif bid <= p["entry"] * (1 - r["stop"] / 100):
            exit_px, why = bid, "stop"
        elif r["target"] and bid >= round(p["entry"] * (1 + r["target"] / 100), 2):
            exit_px, why = round(p["entry"] * (1 + r["target"] / 100), 2), "target"
        elif (v.trail_activate_pct is not None and v.trail_pct is not None
              and p["peak"] >= p["entry"] * (1 + v.trail_activate_pct / 100)
              and bid <= p["peak"] * (1 - v.trail_pct / 100)):
            exit_px, why = bid, "trailing stop"
        elif (v.time_stop_min is not None and held >= v.time_stop_min
              and bid < p["entry"] * (1 + v.time_stop_gain_pct / 100)):
            exit_px, why = bid, "time stop"
        if exit_px is not None:
            pnl = round((exit_px - p["entry"]) * 100, 2)
            s.trades.append({"date": str(today), "symbol": p["symbol"], "entry": p["entry"],
                             "exit": exit_px, "peak": p["peak"], "why": why, "pnl": pnl,
                             "return_pct": round((exit_px / p["entry"] - 1) * 100, 1),
                             "odds": p.get("odds")})
            s.position = None
            return f"{v.name}: sold {p['symbol']} at ${exit_px:.2f} ({why}, {pnl:+.0f})"
        return None

    if s.traded_today or spot is None or mins_to_close <= c.close_before_close_min:
        return None
    if not (r["after"] <= mins_since_open <= r["until"]):
        return None
    if v.follow_bias and not bias_allows(bias, signal):
        signal = None
    if signal is None:
        s.streak_signal, s.streak = None, 0
        return None
    s.streak = s.streak + 1 if signal == s.streak_signal else 1
    s.streak_signal = signal
    need = v.confirm_checks
    if v.against_bias_confirm is not None and bias in ("bullish", "bearish") and not bias_allows(bias, signal):
        need = max(need, v.against_bias_confirm)
    if s.streak < need:
        return None
    cv = replace(c, max_premium=v.max_premium if v.max_premium is not None else c.max_premium)
    pick = ob.pick_contract(cv, spot, quotes, today, "C" if signal == "call" else "P")
    if not pick:
        return None
    sym, ask = pick
    odds = ob.implied_odds(quotes, sym)
    if v.min_odds_pct is not None and (odds is None or odds < v.min_odds_pct):
        return None
    s.position = {"symbol": sym, "entry": ask, "peak": quotes[sym][0], "since_min": mins_since_open,
                  "odds": odds}
    s.traded_today = True
    return f"{v.name}: bought {sym} at ${ask:.2f}" + (f" (market odds {odds:.0f}%)" if odds is not None else "")


def done(c: ob.OptConfig, v: Variant, s: State, mins_since_open: float) -> bool:
    return s.position is None and (s.traded_today or mins_since_open > _rules(c, v)["until"])


def summary(trades: list[dict]) -> dict:
    wins = [t for t in trades if t["pnl"] > 0]
    return {"trades": len(trades), "wins": len(wins),
            "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else None,
            "pnl": round(sum(t["pnl"] for t in trades), 2),
            "avg_return_pct": round(sum(t["return_pct"] for t in trades) / len(trades), 1) if trades else None}
