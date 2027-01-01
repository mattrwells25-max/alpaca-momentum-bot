# Options experiment log

Every variant ever tested is listed here, retired ones included. `review.py --tried N`
uses this count: the more ideas tried, the higher the bar a winner must clear.

Promotion protocol (anti-overfitting):
1. **Build:** variants run in shadow on live quotes. A variant needs 15+ trades and a
   paired t-stat vs `current_rules` above the luck bar `sqrt(2 ln N) + 0.5` (min 2.0).
2. **Freeze:** it becomes a *candidate*. Its rules are frozen; no tweaks after this point.
3. **Test once:** it must win the next full week (holdout): 3+ trades, positive P&L,
   and better than the control. Fail = back to the drawing board, and it still counts as tried.
4. **Ask Matt:** only then, and only if it also meets his +25%-in-a-week bar, does it go
   to Matt for permission. Real money needs his explicit yes.
5. **Watch for regime change:** after any promotion, keep the old rules running in shadow
   and demote if the new rules fall behind for two weeks.

| # | Variant | Started | Status |
|---|---------|---------|--------|
| 1 | current_rules (control) | 2026-12-17 | control |
| 2 | trailing_profit | 2026-12-17 | testing |
| 3 | wait_for_confirmation | 2026-12-17 | testing |
| 4 | time_stop | 2026-12-17 | retired 2026-12-25: matched the control on every trade (the 30-min rule never fired) |
| 5 | closer_to_money | 2026-12-17 | testing |
| 6 | news_bias | 2026-12-17 | testing |
| 7 | news_lean_trailing | 2026-12-17 | retired 2027-01-01: identical to trailing_profit on all 9 trades (the against-news wait never changed an entry) |
| 8 | confirm_closer | 2026-12-21 | testing |
| 9 | market_odds | 2026-12-29 | testing |

## Review 2026-12-25 (week Dec 21-24)
Real paper bot: +18, -23, -16, no trade on the early close. -$21 on a $68 start (-31%). Go-live bar (+25%) not met.
Shadow, 5 trades each so far: closer_to_money +32, news_bias +14 (3 trades), trailing_profit -5, news_lean_trailing -5, wait_for_confirmation -14, current_rules -18, confirm_closer -50 (3 trades). Nothing near 15 trades or the 2.54 luck bar, so nothing promoted.
Losing trades: Dec 22 and Dec 23 entries came right at the 30-minute mark and reversed within 15 minutes.
Note: artifact zips can't be downloaded from the review machine, so this review was rebuilt from the job logs.

## Review 2027-01-01 (week Dec 28-31)
Real paper bot: -16, +1, -1, -3. -$19 on a $54 start (-35%). Go-live bar (+25%) not met. Bankroll is now $35, so the 60% cap limits it to $0.21 contracts: long shots with 2-12% market odds.
Shadow totals since Dec 17: market_odds +124 (3 of 3 wins, t 2.65 vs luck bar 2.60, but only 3 trades), closer_to_money +84 (9), confirm_closer +50 (7), news_bias -13 (5), wait_for_confirmation -16 (9), trailing_profit -41 (9), current_rules -48 (9). Nothing has 15 trades, so nothing promoted.
Losing trades this week: cheap puts with 2-12% market odds hit the stop within minutes when SPY bounced. The variants that paid up for 30-40% odds won the same days.
