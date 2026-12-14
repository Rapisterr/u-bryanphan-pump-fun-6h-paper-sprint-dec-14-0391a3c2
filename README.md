# Pump.fun 6H Paper Sprint Bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Rapisterr/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Rapisterr/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

Entry for the make.fun bounty
[Pump.fun 6H Paper Sprint (Dec 14): Free Entry, Top 10 Paid](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2):
a deterministic paper-trading bot for the `pumpfun-replay` template
(`agent-fun/replay/v2`), ranked by net PnL on a future 6-hour window of
pump.fun bonding-curve data with 10 SOL of paper capital.

## Strategy

Analysis of the dev window showed every broad signal family has negative
mean expectancy after the ~1.25%-per-side curve fees, so the bot trades
less, not more:

- **Selective momentum lottery bets** (max 16, at most 0.15 SOL each, at
  most 2 open, spaced by a cooldown): young coins that already pulled in
  10-50 SOL of real reserves with at least 8 distinct buyers and a buy
  share of at least 75% of volume in the last 150 slots, still within
  10% of their peak price. Exits are price-based: +30% take profit, -12%
  stop loss, a trailing stop armed at +12%, and a 300-slot time stop.
- **Cash guard**: no new momentum entries below 9.7 SOL cash (drawdown
  protection) or above 10.3 SOL cash (lock in a gain).
- **Guardrail filler**: the guardrails need a >=0.01 SOL round trip on
  >=20 coins, so small 0.012 SOL round trips on calm, liquid coins run
  until 26 distinct coins have been traded, each exited quickly. Their
  fee drag is a few ten-thousandths of a SOL each.
- One entry per coin ever, max drawdown kept far below the 50% guardrail,
  fully deterministic: decisions depend only on the hello, batch
  seq/slot and events seen, never on the clock or the network.

On the dev window this graded at +0.059 SOL net PnL over 38 coins with
0.84% max drawdown (guardrails met, two executions byte-identical).

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` protocol shim
- `LICENSE` — MIT
