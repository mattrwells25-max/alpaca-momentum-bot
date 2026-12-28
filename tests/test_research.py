import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import research  # noqa: E402

def test_atm_implied_vol_uses_first_expiry_and_nearest_strike():
    r = research.atm_implied_vol({"SPY261229C00700000": 0.20, "SPY261229P00700000": 0.22,
                                  "SPY261229C00710000": 0.50, "SPY261229C00701000": None,
                                  "SPY261230C00700000": 0.70}, 701)
    assert r["atm_strike"] == 700 and r["implied_vol_pct"] == 21.0
    with pytest.raises(ValueError):
        research.atm_implied_vol({"SPY261229C00700000": None}, 700)


def test_us_events_undoes_the_feeds_date_shift():
    now = dt.datetime(2026, 12, 28, 19)
    rows = [{"country": "United States", "date": "2026-12-29 08:30:00", "event": "Trade", "actual": "-162.70B"},
            {"country": "united_states", "date": "2026-12-30 09:00:00", "event": "HPI", "actual": "-", "consensus": float("nan")},
            {"country": "Japan", "date": "2026-12-29 08:30:00", "event": "GDP"}]
    assert research.us_events(rows, now) == [
        {"time_et": "2026-12-28 08:30", "event": "Trade", "actual": "-162.70B"},
        {"time_et": "2026-12-29 09:00", "event": "HPI"}]
    with pytest.raises(ValueError):   # a result for a future day means the shift is wrong
        research.us_events([{**rows[1], "actual": "1%"}], now)


def test_feed_days():
    d = dt.date
    assert research.feed_days(d(2026, 12, 28)) == ([d(2026, 12, 29), d(2026, 12, 30)], [])
    assert research.feed_days(d(2026, 12, 31)) == ([d(2027, 1, 1)], [d(2027, 1, 1)])
    assert research.feed_days(d(2027, 1, 1)) == ([], [d(2027, 1, 1)])


def test_held_earnings_matches_class_shares():
    rows = [{"symbol": "BRK/B", "report_date": "2027-01-04"}, {"symbol": "EZGO", "report_date": "2027-01-04"}]
    assert [r["symbol"] for r in research.held_earnings(rows, ["BRK.B", "AAPL"])] == ["BRK/B"]


def test_price_read():
    assert [research.price_read(i, 10) for i in (13, 10, 8)] == ["expensive", "fair", "cheap"]


def test_stats():
    pytest.importorskip("gs_quant")   # only installed for the research job
    d0 = dt.date(2026, 1, 1)
    r = research.stats({d0 + dt.timedelta(days=i): 100 * (1.01 if i % 2 else 1.0) for i in range(60)})
    assert 14 < r["realized_vol_22d_pct"] < 18 and r["worst_drawdown_pct"] == -1.0
