import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import review  # noqa: E402


def day(**pnls):
    return {"variants": {n: {"trades": [] if p is None else [{"pnl": p, "return_pct": p}]}
                         for n, p in pnls.items()}}


def test_bar_rises_with_tries():
    assert review.luck_bar(2) == 2.0
    assert review.luck_bar(8) < review.luck_bar(100) < review.luck_bar(1000)


def test_lucky_two_days_is_not_a_candidate():
    days = [day(current_rules=-16, closer=38), day(current_rules=13, closer=47)]
    r = review.evaluate(days, 8)
    assert r["variants"]["closer"]["status"] == "not enough trades yet"


def test_consistent_edge_becomes_candidate():
    days = [day(current_rules=c, better=c + 10 + (i % 3)) for i, c in
            enumerate([5, -10, 8, -12, 15, 3, -7, 9, -4, 11, 6, -9, 12, -3, 7, 2])]
    r = review.evaluate(days, 8)
    assert r["variants"]["better"]["status"] == "candidate"


def test_noisy_edge_is_not_enough():
    days = [day(current_rules=0, noisy=x) for x in [40, -35, 30, -32, 45, -38, 20, -25, 35, -30, 25, -20, 30, -28, 33, -31]]
    r = review.evaluate(days, 8)
    assert r["variants"]["noisy"]["status"] == "not better than control"


def test_holdout_once():
    week = [day(current_rules=-5, cand=10), day(current_rules=3, cand=-2), day(current_rules=1, cand=6)]
    assert review.holdout_passes(week, "cand")["passed"]
    assert not review.holdout_passes(week[:2], "cand")["passed"]  # too few trades
