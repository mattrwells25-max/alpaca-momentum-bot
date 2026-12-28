import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import research  # noqa: E402

TODAY = dt.date(2026, 12, 28)


def row(exp, strike, kind, iv, volume=10):
    return {"expiration": exp, "strike": strike, "option_type": kind, "implied_volatility": iv, "volume": volume}


def test_chain_uses_next_expiry_and_nearest_strike():
    rows = [row("2026-12-28", 700, "call", 0.9), row("2026-12-29", 700, "call", 0.20),
            row("2026-12-29", 700, "put", 0.22, 30), row("2026-12-29", 710, "call", 0.5),
            row("2026-12-30", 700, "call", 0.7)]
    r = research.chain_summary(rows, 701, TODAY)
    assert r["expiry"] == "2026-12-29" and r["atm_strike"] == 700
    assert r["implied_vol_pct"] == 21.0 and r["put_call_volume"] == 1.5


def test_chain_without_data_fails():
    with pytest.raises(ValueError):
        research.chain_summary([row("2026-12-28", 700, "call", 0.2)], 700, TODAY)
    with pytest.raises(ValueError):
        research.chain_summary([row("2026-12-29", 700, "call", 0)], 700, TODAY)


def test_price_read():
    assert [research.price_read(i, 10) for i in (13, 10, 8)] == ["expensive", "fair", "cheap"]


def test_stats():
    pytest.importorskip("gs_quant")   # only installed for the research job
    d0 = dt.date(2026, 1, 1)
    r = research.stats({d0 + dt.timedelta(days=i): 100 * (1.01 if i % 2 else 1.0) for i in range(60)})
    assert 14 < r["realized_vol_22d_pct"] < 18 and r["worst_drawdown_pct"] == -1.0
