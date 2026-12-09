import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402
import scanner  # noqa: E402

cfg = bot.Config.load(ROOT / "config.yaml")
UP = [100 + i * 0.2 for i in range(300)]       # steady uptrend
DOWN = [200 - i * 0.2 for i in range(300)]     # downtrend


def test_analyze_gap():
    r = scanner.analyze("AAPL", UP, [(UP[-1] * 1.02, 500), (UP[-1] * 1.03, 700)], cfg)
    assert r["gap_pct"] == 3.0 and r["pre_volume"] == 1200 and r["above_200d"]


def test_analyze_missing_data():
    assert scanner.analyze("X", [], [(1, 1)], cfg) is None
    assert scanner.analyze("X", UP, [], cfg) is None


def test_rank_filters_and_bias():
    rows = [
        scanner.analyze("AAPL", UP, [(UP[-1] * 1.03, 100)], cfg),   # long candidate
        scanner.analyze("MSFT", UP, [(UP[-1] * 1.005, 100)], cfg),  # gap too small
        scanner.analyze("INTC", DOWN, [(DOWN[-1] * 1.05, 100)], cfg),  # downtrend: excluded
        scanner.analyze("TSLA", UP, [(UP[-1] * 0.95, 100)], cfg),   # gap down
        scanner.analyze("SPY", UP, [(UP[-1] * 1.004, 100)], cfg),
    ]
    out = scanner.rank(rows, 1.0, 8)
    assert [r["symbol"] for r in out["long_candidates"]] == ["AAPL"]
    assert [r["symbol"] for r in out["gap_downs"]] == ["TSLA"]
    assert out["market_bias"] == "up"
