import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402

MONDAY = dt.date(2026, 12, 7)
TUESDAY = dt.date(2026, 12, 8)


@pytest.fixture
def cfg():
    return bot.Config.load(ROOT / "config.yaml")


def acct(equity=100.0, cash=100.0, blocked=False):
    return {"equity": equity, "last_equity": equity, "cash": cash, "blocked": blocked}


def pos(mv, plpc=0.0, intraday=0.0):
    return {"market_value": mv, "cost_basis": mv / (1 + plpc), "plpc": plpc, "intraday_pl": intraday}


def run(cfg, **kw):
    args = dict(today=MONDAY, kill=False, market_open=True, account=acct(), positions={},
                targets=["AAPL", "MSFT", "NVDA", "AMZN", "META"])
    args.update(kw)
    return bot.decide(cfg, **args)


def rising(n, start=100.0, step=0.5):
    return [start + i * step for i in range(n)]


# --- signals ---

def test_pick_targets_ranks_by_momentum(cfg):
    bars = {"SPY": rising(300)}
    for i, s in enumerate(cfg.universe):
        bars[s] = rising(300, step=0.1 + i * 0.01)
    picked, diag = bot.pick_targets(cfg, bars)
    assert diag["regime"] == "risk-on"
    assert picked == cfg.universe[::-1][:5]  # steepest climbers last in the list


def test_risk_off_holds_cash(cfg):
    spy = rising(250) + [50.0] * 50  # crash below the 200-day average
    picked, diag = bot.pick_targets(cfg, {"SPY": spy, "AAPL": rising(300)})
    assert picked == [] and "risk-off" in diag["regime"]


def test_stock_below_sma_excluded(cfg):
    bars = {"SPY": rising(300), "AAPL": rising(300), "MSFT": rising(280) + [10.0] * 20}
    picked, _ = bot.pick_targets(cfg, bars)
    assert "AAPL" in picked and "MSFT" not in picked


# --- decisions ---

def test_first_buy_splits_budget(cfg):
    d = run(cfg)
    assert d["action"] == "trade" and d["sells"] == []
    assert d["buys"] == {s: 20.0 for s in ["AAPL", "MSFT", "NVDA", "AMZN", "META"]}


def test_capital_cap_with_big_paper_account(cfg):
    d = run(cfg, account=acct(equity=100_000, cash=100_000))
    assert sum(d["buys"].values()) <= cfg.max_capital
    assert max(d["buys"].values()) <= cfg.max_capital * cfg.max_position_pct / 100


def test_never_spends_more_than_cash(cfg):
    d = run(cfg, account=acct(equity=100, cash=30))
    assert sum(d["buys"].values()) <= 30


def test_kill_switch_trades_nothing(cfg):
    d = run(cfg, kill=True, positions={"AAPL": pos(20)})
    assert d["action"] == "halt" and d["buys"] == {} and d["sells"] == []


def test_kill_switch_liquidate(cfg):
    cfg.kill_switch_liquidate = True
    d = run(cfg, kill=True, positions={"AAPL": pos(20), "MSFT": pos(20)})
    assert d["sells"] == ["AAPL", "MSFT"] and d["buys"] == {}


def test_market_closed(cfg):
    assert run(cfg, market_open=False)["action"] == "skip"


def test_blocked_account(cfg):
    assert run(cfg, account=acct(blocked=True))["action"] == "halt"


def test_equity_floor_liquidates(cfg):
    d = run(cfg, account=acct(equity=50, cash=10), positions={"AAPL": pos(40)})
    assert d["action"] == "halt" and d["sells"] == ["AAPL"] and d["buys"] == {}


def test_stop_loss_runs_on_non_rebalance_day(cfg):
    d = run(cfg, today=TUESDAY, targets=None,
            positions={"AAPL": pos(17, plpc=-0.16), "MSFT": pos(21, plpc=0.05)})
    assert d["sells"] == ["AAPL"] and d["buys"] == {}


def test_stopped_out_stock_not_rebought(cfg):
    d = run(cfg, account=acct(cash=20), positions={"AAPL": pos(16, plpc=-0.2)})
    assert "AAPL" in d["sells"] and "AAPL" not in d["buys"]


def test_daily_loss_limit_blocks_buys_not_sells(cfg):
    positions = {"AAPL": pos(19, intraday=-1.5), "TSLA": pos(18, intraday=-1.5)}
    d = run(cfg, account=acct(cash=60), positions=positions)
    assert d["buys"] == {} and d["sells"] == ["TSLA"]
    assert any("daily loss limit" in r for r in d["reasons"])


def test_rebalance_sells_dropouts(cfg):
    d = run(cfg, account=acct(cash=80), positions={"TSLA": pos(20)})
    assert d["sells"] == ["TSLA"] and "TSLA" not in d["buys"]


def test_no_trades_when_on_target(cfg):
    positions = {s: pos(20) for s in ["AAPL", "MSFT", "NVDA", "AMZN", "META"]}
    d = run(cfg, account=acct(cash=0), positions=positions)
    assert d["action"] == "none"


def test_order_cap(cfg):
    cfg.max_orders_per_run = 3
    d = run(cfg, account=acct(cash=60), positions={s: pos(10) for s in ["TSLA", "XOM"]})
    assert len(d["sells"]) + len(d["buys"]) == 3 and len(d["sells"]) == 2


def test_live_mode_refused_without_env(cfg, monkeypatch):
    cfg.mode = "live"
    monkeypatch.setenv("ALPACA_API_KEY", "x")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "y")
    monkeypatch.delenv("ALPACA_ALLOW_LIVE", raising=False)
    with pytest.raises(SystemExit, match="Refusing"):
        bot.make_client(cfg)


def test_kill_switch_file(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("BOT_KILL_SWITCH", raising=False)
    assert not bot.kill_switch_on(cfg, tmp_path)
    (tmp_path / "KILL_SWITCH").touch()
    assert bot.kill_switch_on(cfg, tmp_path)
