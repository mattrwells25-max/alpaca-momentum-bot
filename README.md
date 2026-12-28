# Alpaca momentum + options bot

Splits a small budget 50/50 on Alpaca:

- **Stocks ($50, `bot.py`):** 12-1 month momentum in large-cap US stocks, weekly rebalance.
- **Options ($50, `options_bot.py`):** each morning, if SPY is up on the day, buys one
  out-of-the-money SPY call expiring that day (or a put if SPY is down on the day) for $0.05 to $0.30 ($5 to $30). It sells at
  +50% or -50%, and always by 3:30pm ET. It buys only, never writes options, and stops
  once its $50 is used up. Every run's log has a P&L summary with win rate and realized
  P&L, under Actions > options > any run > Summary. **Paper trading by default.** See the docstring at the top of `bot.py` for the
full strategy and guardrails; every setting lives in `config.yaml`.

## Shadow tests (paper-only experiments)

Alongside the real options bot, `shadow.py` simulates alternative rules on the same live
quotes without placing orders: a trailing profit stop, waiting for confirmation, a time
stop, and buying nearer the money. They're set under `options.shadow_variants` in
`config.yaml`. Each day's simulated trades are saved as a `shadow-*` artifact on the
options run, and a variant replaces the live rules only after it does better over enough
trades and Matt approves.

## Pre-market scan

`scanner.py` runs at 6:00am Mountain (8:00am ET) on weekdays. It checks pre-market gaps,
volume, trend and news across the stock universe plus a watch list, and lists possible buys
for the open and gap-downs to avoid. It's read-only: it suggests and never trades. Its
output is the `premarket` artifact on each run of the `premarket` workflow.

## Research tools (read-only)

The `research` workflow (Actions > research > Run workflow) uses outside tools to inform
decisions. It places no orders, and the trading jobs don't depend on it.

- **OpenBB:** US economic events today and tomorrow (not Fridays), and upcoming earnings for the bot's stocks.
- **GS Quant:** volatility, RSI and drawdown per stock, and whether SPY options look cheap or
  expensive against SPY's recent moves. Its pricing models need a Goldman Sachs client login, so
  only its offline statistics are used.
- **Alpaca MCP server** (`.mcp.json`): lets Claude look up Alpaca market data directly. Set to
  paper and data-only toolsets, so it can't place orders.
- **TradingAgents:** AI research agents. Type a question when running the workflow. Needs
  `TAURIC_API_KEY` or `ANTHROPIC_API_KEY` in repo secrets, which bills that account.
- **Jane Street's Socratic tutor** (`.claude/skills/socratic-tutor`): a teaching skill, not a
  trading one. Ask Claude "teach me options".

## Where it runs

GitHub Actions in a private repo. Stocks run every weekday at 15:30 UTC
(`.github/workflows/trade.yml`). Options run every 15 minutes in market hours
(`.github/workflows/options.yml`). GitHub's schedule can be late by 5 to 15 minutes, which
matters for 0DTE options, so exits can be slower than intended.
It's free, runs whether or not your computer is on, keeps your keys in encrypted repo
secrets, and keeps a log of every run. The safety tests run first, and the bot won't trade
if any of them fail.

## Setup

1. In the repo: Settings > Secrets and variables > Actions > **New repository secret**.
   Add `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` (your **paper** keys).
2. Actions tab > `trade` > **Run workflow** with "dry run" ticked and "force rebalance" ticked.
   The log shows what it would buy and why, without placing orders.
3. That's it. The schedule takes over from there.

## Dashboard data

`export_dashboard.py` is a read-only export (it never places or cancels orders). The
`dashboard-data` workflow runs it hourly in market hours and after the close, and writes
`data.json` to the `dashboard-data` branch: account, equity history, daily P&L, positions,
orders, fills, closed trades, momentum scores and an options screener. The Astra
dashboard reads that file. If repo secrets `LIVE_ALPACA_API_KEY` and `LIVE_ALPACA_SECRET_KEY`
exist, it also writes `live.json` for the real-money account (read-only); otherwise
`live.json` just says real money is pending. Screener settings can go under a `dashboard:` key in
`config.yaml` (`screener_symbols`, `screener_max_dte`, `screener_strike_band_pct`,
`screener_per_symbol`).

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

- Same-day calls priced under $0.30 are far out of the money and usually expire worthless.
  The strategy needs its occasional big winners to pay for the many small losses. Judge it
  by the logged win rate and P&L over at least a month of paper trades before risking money.
- Options quotes use Alpaca's free "indicative" feed, which is delayed and approximate.

- Momentum works on average over long periods but has sharp losing streaks; nothing here
  predicts returns. With ~$100, per-trade results will be noisy.
- Paper fills are simulated and more generous than real fills.
- Frequent selling in a taxable account creates short-term capital gains.
