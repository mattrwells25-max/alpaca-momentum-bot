import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import export_dashboard as ed  # noqa: E402


def fill(sym, side, qty, px, t):
    return {"symbol": sym, "side": side, "qty": str(qty), "price": str(px), "transaction_time": t}


def test_round_trips_fifo_and_option_multiplier():
    fills = [fill("AAPL", "buy", 1, 100, "2026-12-01T15:00:00Z"),
             fill("AAPL", "buy", 1, 110, "2026-12-02T15:00:00Z"),
             fill("AAPL", "sell", 1.5, 120, "2026-12-03T15:00:00Z"),
             fill("SPY261209C00690000", "buy", 1, 0.20, "2026-12-09T15:00:00Z"),
             fill("SPY261209C00690000", "sell", 1, 0.30, "2026-12-09T16:00:00Z")]
    trips = ed.round_trips(fills)
    stock, opt = trips
    assert stock["qty"] == 1.5 and stock["pnl"] == round(1.5 * 120 - (100 + 0.5 * 110), 2)
    assert opt["kind"] == "option" and opt["pnl"] == 10.0


def test_sell_without_buy_is_ignored():
    assert ed.round_trips([fill("X", "sell", 1, 5, "2026-12-01")]) == []


def test_daily_rows_skip_missing_and_add_realized():
    ts = int(dt.datetime(2026, 12, 9, 12, tzinfo=dt.timezone.utc).timestamp())
    rows = ed.daily_rows([ts, ts + 86400], [100, None], [1.5, 0], [0.015, 0],
                         [{"closed": "2026-12-09T16:00:00Z", "pnl": 2.0}],
                         [{"transaction_time": "2026-12-09T15:00:00Z"}])
    assert rows == [{"date": "2026-12-09", "equity": 100.0, "pnl": 1.5, "pnl_pct": 1.5,
                     "realized": 2.0, "fills": 1}]


def test_score_bounds_and_nan_safe():
    c = {"type": "call", "spread_pct": 5, "delta": 0.4, "breakeven_move_pct": 1, "dte": 10}
    s, why = ed.score_contract(c, {"ret_20d": 3, "above_sma20": True})
    assert 0 <= s <= 100 and "matches trend" in why
    assert ed._f(float("nan")) is None
