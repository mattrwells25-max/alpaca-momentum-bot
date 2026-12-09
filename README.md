# Alpaca momentum bot

Trades a small budget (default $100) in large-cap US stocks on Alpaca, using 12-1 month
momentum. **Paper trading by default.** See the docstring at the top of `bot.py` for the
full strategy and guardrails; every setting lives in `config.yaml`.

## Where it runs

GitHub Actions in a private repo, every weekday at 15:30 UTC (`.github/workflows/trade.yml`).
It's free, runs whether or not your computer is on, keeps your keys in encrypted repo
secrets, and keeps a log of every run. The safety tests run first, and the bot won't trade
if any of them fail.

## Setup

1. In the repo: Settings > Secrets and variables > Actions > **New repository secret**.
   Add `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` (your **paper** keys).
2. Actions tab > `trade` > **Run workflow** with "dry run" ticked and "force rebalance" ticked.
   The log shows what it would buy and why, without placing orders.
3. That's it. The schedule takes over from there.

## Controls

| To... | Do this |
|---|---|
| Stop all trading now | Settings > Variables > add `BOT_KILL_SWITCH` = `1` (or set `kill_switch: true` in config) |
| Stop and sell everything | Also set `kill_switch_liquidate: true` in config |
| Change budget or risk | Edit `guardrails` in `config.yaml` |
| See what it did | Actions tab > any run > `run.json` artifact, or your Alpaca dashboard |

## Going live (not yet)

Real money needs **three** deliberate changes: live keys in the secrets, `mode: live` in
config, and repo variable `ALPACA_ALLOW_LIVE` = `I_UNDERSTAND`. Without all three it refuses.

## Run locally

```
pip install -r requirements.txt
pytest -q tests
ALPACA_API_KEY=... ALPACA_SECRET_KEY=... python bot.py --dry-run --force-rebalance
```

## Caveats

- Momentum works on average over long periods but has sharp losing streaks; nothing here
  predicts returns. With ~$100, per-trade results will be noisy.
- Paper fills are simulated and more generous than real fills.
- Frequent selling in a taxable account creates short-term capital gains.
