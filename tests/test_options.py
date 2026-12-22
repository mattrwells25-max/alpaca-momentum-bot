import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import options_bot as ob  # noqa: E402

TODAY = dt.date(2026, 12, 9)


@pytest.fixture
def c():
    return ob.OptConfig.load(ROOT / "config.yaml")


def sym(strike, cp="C", day=TODAY):
    return f"SPY{day:%y%m%d}{cp}{int(strike * 1000):08d}"


def run(c, **kw):
    a = dict(kill=False, market_open=True, mins_since_open=45, mins_to_close=345, position=None,
             open_orders=[], entered_today=False, bankroll=50.0, signal="call",
             contract=(sym(690), 0.25))
    a.update(kw)
    return ob.decide_options(c, **a)


def test_parse_occ():
    assert ob.parse_occ("SPY261209C00690000") == ("SPY", TODAY, "C", 690.0)
    assert ob.parse_occ("AAPL") is None


def test_pick_contract_closest_affordable(c):
    quotes = {sym(685): (0.9, 1.0), sym(688): (0.22, 0.28), sym(690): (0.12, 0.15),
              sym(689, "P"): (0.2, 0.25), sym(688, day=TODAY + dt.timedelta(1)): (0.2, 0.25),
              sym(689): (0.05, 0.29)}  # spread too wide
    assert ob.pick_contract(c, 686.0, quotes, TODAY) == (sym(688), 0.28)


def test_pick_contract_none_in_range(c):
    assert ob.pick_contract(c, 686.0, {sym(687): (0.5, 0.6)}, TODAY) is None


def test_buys_one_contract(c):
    d = run(c)
    assert d["action"] == "buy" and d["limit"] == 0.25


def test_no_entry_without_signal(c):
    assert run(c, signal=None)["action"] == "none"


def test_one_trade_per_day(c):
    assert run(c, entered_today=True)["action"] == "none"


def test_entry_window(c):
    assert run(c, mins_since_open=10)["action"] == "none"
    assert run(c, mins_since_open=200)["action"] == "none"


def test_budget_exhausted(c):
    d = run(c, bankroll=20.0)
    assert d["action"] == "none" and "budget" in d["reason"]


def test_places_profit_target(c):
    pos = {"symbol": sym(690), "qty": 1, "entry": 0.20, "bid": 0.21}
    d = run(c, position=pos)
    assert d["action"] == "place_target" and d["limit"] == 0.30


def test_stop_loss(c):
    pos = {"symbol": sym(690), "qty": 1, "entry": 0.20, "bid": 0.10}
    d = run(c, position=pos, open_orders=[{"id": "t", "side": "sell", "age_min": 30}])
    assert d["action"] == "stop" and d["cancel"] == ["t"]


def test_hold_with_target_resting(c):
    pos = {"symbol": sym(690), "qty": 1, "entry": 0.20, "bid": 0.18}
    d = run(c, position=pos, open_orders=[{"id": "t", "side": "sell", "age_min": 30}])
    assert d["action"] == "hold"


def test_always_out_before_close(c):
    pos = {"symbol": sym(690), "qty": 1, "entry": 0.20, "bid": 0.25}
    d = run(c, mins_to_close=25, position=pos, open_orders=[{"id": "t", "side": "sell", "age_min": 30}])
    assert d["action"] == "exit_all" and d["cancel"] == ["t"]


def test_kill_switch_exits(c):
    pos = {"symbol": sym(690), "qty": 1, "entry": 0.20, "bid": 0.25}
    assert run(c, kill=True, position=pos)["action"] == "exit_all"
    assert run(c, kill=True)["action"] == "none"


def test_cancel_stale_buy(c):
    d = run(c, open_orders=[{"id": "b", "side": "buy", "age_min": 20}])
    assert d["action"] == "cancel" and d["cancel"] == ["b"]


def test_market_closed(c):
    assert run(c, market_open=False)["action"] == "none"


def test_pnl_report():
    fills = [
        {"symbol": sym(690, day=dt.date(2026, 12, 7)), "side": "buy", "qty": "1", "price": "0.20", "transaction_time": "2026-12-07T15:10:00Z"},
        {"symbol": sym(690, day=dt.date(2026, 12, 7)), "side": "sell", "qty": "1", "price": "0.30", "transaction_time": "2026-12-07T16:00:00Z"},
        {"symbol": sym(691, day=dt.date(2026, 12, 8)), "side": "buy", "qty": "1", "price": "0.25", "transaction_time": "2026-12-08T15:10:00Z"},
        {"symbol": sym(691, day=dt.date(2026, 12, 8)), "side": "sell", "qty": "1", "price": "0.10", "transaction_time": "2026-12-08T16:00:00Z"},
        {"symbol": sym(692), "side": "buy", "qty": "1", "price": "0.15", "transaction_time": "2026-12-09T15:10:00Z"},
        {"symbol": "AAPL", "side": "buy", "qty": "0.1", "price": "200", "transaction_time": "2026-12-09T15:10:00Z"},
    ]
    r = ob.option_pnl(fills, TODAY)
    assert r["trades"] == 2 and r["wins"] == 1 and r["win_rate"] == 50.0
    assert r["realized_pnl"] == -5.0 and r["open_cost"] == 15.0


def test_expired_unsold_counts_as_loss():
    fills = [{"symbol": sym(690, day=dt.date(2026, 12, 7)), "side": "buy", "qty": "1", "price": "0.20",
              "transaction_time": "2026-12-07T15:10:00Z"}]
    r = ob.option_pnl(fills, TODAY)
    assert r["trades"] == 1 and r["realized_pnl"] == -20.0


def test_pick_put_contract(c):
    quotes = {sym(684, "P"): (0.22, 0.27), sym(682, "P"): (0.10, 0.12), sym(686, "P"): (1.0, 1.1),
              sym(688, "C"): (0.2, 0.25), sym(670, "P"): (0.05, 0.06)}  # 670 too far OTM
    assert ob.pick_contract(c, 685.0, quotes, TODAY, "P") == (sym(684, "P"), 0.27)


def test_buys_put_on_down_signal(c):
    d = run(c, signal="put", contract=(sym(684, "P"), 0.27))
    assert d["action"] == "buy" and d["symbol"] == sym(684, "P")


def test_pnl_split_calls_and_puts():
    d7 = dt.date(2026, 12, 7)
    fills = [
        {"symbol": sym(690, day=d7), "side": "buy", "qty": "1", "price": "0.20", "transaction_time": "2026-12-07T15:00:00Z"},
        {"symbol": sym(690, day=d7), "side": "sell", "qty": "1", "price": "0.30", "transaction_time": "2026-12-07T16:00:00Z"},
        {"symbol": sym(680, "P", d7), "side": "buy", "qty": "1", "price": "0.25", "transaction_time": "2026-12-07T15:00:00Z"},
        {"symbol": sym(680, "P", d7), "side": "sell", "qty": "1", "price": "0.05", "transaction_time": "2026-12-07T19:00:00Z"},
    ]
    r = ob.option_pnl(fills, TODAY)
    assert r["calls"]["realized_pnl"] == 10.0 and r["calls"]["win_rate"] == 100.0
    assert r["puts"]["realized_pnl"] == -20.0 and r["puts"]["wins"] == 0
    assert r["realized_pnl"] == -10.0


def test_compounding_scales_with_bankroll(c):
    c.compound, c.risk_per_trade_pct, c.max_premium_cap = True, 60, 1.00
    assert ob.effective_max_premium(c, 50) == 0.30
    assert ob.effective_max_premium(c, 78) == 0.46
    assert ob.effective_max_premium(c, 500) == 1.00   # hard cap
    assert ob.effective_max_premium(c, 30) == 0.18    # shrinks after losses
    assert ob.effective_max_premium(c, -5) == 0.0


def test_no_compounding_keeps_fixed_cap(c):
    c.compound = False
    assert ob.effective_max_premium(c, 500) == c.max_premium


def test_live_options_locked_without_allow(c, monkeypatch):
    c.mode = "live"
    monkeypatch.delenv("ALPACA_ALLOW_LIVE", raising=False)
    monkeypatch.setenv("LIVE_ALPACA_API_KEY", "x")
    monkeypatch.setenv("LIVE_ALPACA_SECRET_KEY", "y")
    with pytest.raises(SystemExit, match="Refusing"):
        ob.make_opt_client(c)


def test_live_options_need_live_keys(c, monkeypatch):
    c.mode = "live"
    monkeypatch.setenv("ALPACA_ALLOW_LIVE", "I_UNDERSTAND")
    monkeypatch.delenv("LIVE_ALPACA_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="LIVE_ALPACA"):
        ob.make_opt_client(c)
