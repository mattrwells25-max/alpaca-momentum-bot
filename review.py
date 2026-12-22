"""Weekly review of shadow-tested options variants, with guards against overfitting.

Lessons applied (from "Backtest Overfitting", Quant Finance From Scratch, part 46):
  1. Testing many rules makes the best one look good by luck alone. The more
     variants we've ever tried, the higher the bar a winner must clear.
  2. Build in-sample, test out-of-sample ONCE. A variant that clears the bar only
     becomes a "candidate"; it must then pass a fresh holdout week, with no rule
     changes in between, before Matt is asked about it.
  3. Markets change regime, so a promoted rule keeps being compared with the
     control and is demoted if it falls behind.

Usage:  python review.py DIR_WITH_SHADOW_JSON [--tried N]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

CONTROL = "current_rules"
MIN_TRADES = 15          # fewer trades than this proves nothing
MIN_HOLDOUT_TRADES = 3   # a holdout week must have at least this many trades


def luck_bar(n_tried: int) -> float:
    """t-stat a winner must beat. The expected best of N pure-luck results grows
    roughly like sqrt(2 ln N), so the bar rises with every variant we've tried."""
    return max(2.0, math.sqrt(2 * math.log(max(n_tried, 2))) + 0.5)


def paired_days(days: list[dict], name: str) -> list[float]:
    """Daily P&L difference (variant minus control) on days both had data."""
    out = []
    for d in days:
        v = d["variants"]
        if name in v and CONTROL in v:
            a = sum(t["pnl"] for t in v[name]["trades"])
            b = sum(t["pnl"] for t in v[CONTROL]["trades"])
            out.append(a - b)
    return out


def t_stat(xs: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    sd = (sum((x - m) ** 2 for x in xs) / (n - 1)) ** 0.5
    if sd == 0:
        return math.inf if m > 0 else (-math.inf if m < 0 else 0.0)
    return m / (sd / n ** 0.5)


def evaluate(days: list[dict], n_tried: int) -> dict:
    """days: shadow-*.json contents, oldest first."""
    names = sorted({n for d in days for n in d["variants"]})
    bar = luck_bar(n_tried)
    report = {"days": len(days), "variants_tried": n_tried, "luck_bar_t": round(bar, 2), "variants": {}}
    for n in names:
        trades = [t for d in days for t in d["variants"].get(n, {}).get("trades", [])]
        diffs = paired_days(days, n)
        t = t_stat(diffs) if n != CONTROL else None
        enough = len(trades) >= MIN_TRADES
        status = "control" if n == CONTROL else (
            "candidate" if enough and t is not None and t >= bar else
            "not enough trades yet" if not enough else "not better than control")
        report["variants"][n] = {
            "trades": len(trades), "wins": sum(t_["pnl"] > 0 for t_ in trades),
            "pnl": round(sum(t_["pnl"] for t_ in trades), 2),
            "avg_return_pct": round(sum(t_["return_pct"] for t_ in trades) / len(trades), 1) if trades else None,
            "t_vs_control": None if t is None else (round(t, 2) if math.isfinite(t) else str(t)),
            "status": status}
    return report


def holdout_passes(week_days: list[dict], name: str) -> dict:
    """Out-of-sample check, used once, on a week that began after the variant
    became a candidate. It must make money and beat the control that week."""
    trades = [t for d in week_days for t in d["variants"].get(name, {}).get("trades", [])]
    ctrl = [t for d in week_days for t in d["variants"].get(CONTROL, {}).get("trades", [])]
    pnl, cpnl = sum(t["pnl"] for t in trades), sum(t["pnl"] for t in ctrl)
    ok = len(trades) >= MIN_HOLDOUT_TRADES and pnl > 0 and pnl > cpnl
    return {"variant": name, "trades": len(trades), "pnl": round(pnl, 2),
            "control_pnl": round(cpnl, 2), "passed": ok}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--tried", type=int, default=None, help="variants ever tested (default: count in files)")
    a = ap.parse_args(argv)
    files = sorted(Path(a.dir).glob("**/shadow-*.json"))
    days = [json.loads(f.read_text()) for f in files]
    n = a.tried or len({v for d in days for v in d["variants"]})
    print(json.dumps(evaluate(days, n), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
