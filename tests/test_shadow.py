import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import options_bot as ob  # noqa: E402
import shadow  # noqa: E402

TODAY = dt.date(2026, 12, 16)
SYM = f"SPY{TODAY:%y%m%d}C00697000"


@pytest.fixture
def c():
    return ob.OptConfig.load(ROOT / "config.yaml")


def go(c, v, s, minute, bid, ask=None, signal="call", spot=695.0, to_close=None):
    ask = ask if ask is not None else bid + 0.02
    return shadow.sim_step(c, v, s, today=TODAY, mins_since_open=minute,
                           mins_to_close=390 - minute if to_close is None else to_close,
                           spot=spot, signal=signal, quotes={SYM: (bid, ask)})


def test_enters_at_ask_once(c):
    v, s = shadow.Variant("x"), shadow.State()
    assert "bought" in go(c, v, s, 40, 0.20, 0.22)
    assert s.position["entry"] == 0.22 and s.traded_today
    go(c, v, s, 42, 0.21)
    assert len(s.trades) == 0


def test_fixed_target_and_stop(c):
    v, s = shadow.Variant("x"), shadow.State()
    go(c, v, s, 40, 0.18, 0.20)
    go(c, v, s, 44, 0.31)
    assert s.trades[-1]["why"] == "target" and s.trades[-1]["exit"] == 0.30
    s2 = shadow.State()
    go(c, v, s2, 40, 0.18, 0.20)
    go(c, v, s2, 44, 0.09)
    assert s2.trades[-1]["why"] == "stop" and s2.trades[-1]["pnl"] == -11.0


def test_trailing_lets_winner_run_then_locks_profit(c):
    v = shadow.Variant("trail", profit_target_pct=0, trail_activate_pct=25, trail_pct=20)
    s = shadow.State()
    go(c, v, s, 40, 0.18, 0.20)
    go(c, v, s, 42, 0.35)          # +75%: no fixed target, keeps running
    go(c, v, s, 44, 0.50)          # new peak
    assert s.position
    go(c, v, s, 46, 0.39)          # 22% off the 0.50 peak
    t = s.trades[-1]
    assert t["why"] == "trailing stop" and t["exit"] == 0.39 and t["pnl"] == 19.0


def test_time_stop(c):
    v, s = shadow.Variant("t", time_stop_min=30, time_stop_gain_pct=10), shadow.State()
    go(c, v, s, 40, 0.18, 0.20)
    go(c, v, s, 60, 0.19)
    assert s.position
    go(c, v, s, 71, 0.19)
    assert s.trades[-1]["why"] == "time stop"


def test_confirmation_needs_streak_and_later_start(c):
    v, s = shadow.Variant("w", entry_after_open_min=60, confirm_checks=3), shadow.State()
    assert go(c, v, s, 40, 0.2) is None          # too early
    go(c, v, s, 61, 0.2)
    go(c, v, s, 63, 0.2, signal=None)            # streak broken
    go(c, v, s, 65, 0.2)
    go(c, v, s, 67, 0.2)
    assert s.position is None
    go(c, v, s, 69, 0.2)
    assert s.position is not None


def test_close_out(c):
    v, s = shadow.Variant("x"), shadow.State()
    go(c, v, s, 40, 0.18, 0.20)
    go(c, v, s, 365, 0.15, to_close=25)
    assert s.trades[-1]["why"] == "close-out"


def test_max_premium_override(c):
    v, s = shadow.Variant("closer", max_premium=1.00), shadow.State()
    go(c, v, s, 40, 0.80, 0.85)
    assert s.position and s.position["entry"] == 0.85
    s2 = shadow.State()
    go(c, shadow.Variant("x"), s2, 40, 0.80, 0.85)
    assert s2.position is None


def test_summary():
    t = [{"pnl": 10, "return_pct": 50}, {"pnl": -5, "return_pct": -25}]
    assert shadow.summary(t) == {"trades": 2, "wins": 1, "win_rate": 50.0, "pnl": 5, "avg_return_pct": 12.5}


def test_news_bias_filters_direction(c):
    v = shadow.Variant("nb", follow_bias=True)
    s = shadow.State()
    shadow.sim_step(c, v, s, today=TODAY, mins_since_open=40, mins_to_close=350, spot=695.0,
                    signal="call", quotes={SYM: (0.2, 0.22)}, bias="bearish")
    assert s.position is None
    shadow.sim_step(c, v, s, today=TODAY, mins_since_open=42, mins_to_close=348, spot=695.0,
                    signal="call", quotes={SYM: (0.2, 0.22)}, bias="bullish")
    assert s.position is not None
    s2 = shadow.State()
    shadow.sim_step(c, v, s2, today=TODAY, mins_since_open=40, mins_to_close=350, spot=695.0,
                    signal="call", quotes={SYM: (0.2, 0.22)}, bias=None)
    assert s2.position is None


def test_news_lean_allows_against_bias_with_confirmation(c):
    v = shadow.Variant("lean", against_bias_confirm=3)
    s = shadow.State()
    for m in (40, 42):
        shadow.sim_step(c, v, s, today=TODAY, mins_since_open=m, mins_to_close=390 - m, spot=695.0,
                        signal="call", quotes={SYM: (0.2, 0.22)}, bias="bearish")
    assert s.position is None
    shadow.sim_step(c, v, s, today=TODAY, mins_since_open=44, mins_to_close=346, spot=695.0,
                    signal="call", quotes={SYM: (0.2, 0.22)}, bias="bearish")
    assert s.position is not None
    s2 = shadow.State()
    shadow.sim_step(c, v, s2, today=TODAY, mins_since_open=40, mins_to_close=350, spot=695.0,
                    signal="call", quotes={SYM: (0.2, 0.22)}, bias="bullish")
    assert s2.position is not None


def test_implied_odds_from_neighbouring_strikes():
    c1, c2 = f"SPY{TODAY:%y%m%d}C00697000", f"SPY{TODAY:%y%m%d}C00698000"
    p1, p2 = f"SPY{TODAY:%y%m%d}P00693000", f"SPY{TODAY:%y%m%d}P00692000"
    q = {c1: (0.29, 0.31), c2: (0.09, 0.11), p1: (0.24, 0.26), p2: (0.14, 0.16)}
    assert ob.implied_odds(q, c1) == 20.0   # (0.30 - 0.10) / 1
    assert ob.implied_odds(q, p1) == 10.0   # (0.25 - 0.15) / 1
    assert ob.implied_odds(q, c2) is None   # no strike above to compare with


def test_min_odds_variant_skips_long_shots(c):
    up = f"SPY{TODAY:%y%m%d}C00698000"
    v, s = shadow.Variant("odds", min_odds_pct=25), shadow.State()
    q = {SYM: (0.20, 0.22), up: (0.09, 0.11)}   # market odds about 11%
    assert shadow.sim_step(c, v, s, today=TODAY, mins_since_open=40, mins_to_close=350,
                           spot=695.0, signal="call", quotes=q) is None
    q = {SYM: (0.40, 0.42), up: (0.09, 0.11)}   # about 31%
    c2 = ob.OptConfig(**{**c.__dict__, "max_premium": 1.0})
    note = shadow.sim_step(c2, v, s, today=TODAY, mins_since_open=40, mins_to_close=350,
                           spot=695.0, signal="call", quotes=q)
    assert note and "market odds 31%" in note
