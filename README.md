# Flow-Rider: Pump.fun 6h Paper Sprint Bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/konzlodon74-dot/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/konzlodon74-dot/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Bounty: https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815

A deterministic Python bot for the pump.fun 6 hour paper-trading replay:
10 SOL of paper capital, at most 5 open positions, ranked by net PnL after
fees, with a guardrail of round trips of at least 0.01 SOL on at least 20
distinct coins and a 50% max drawdown limit.

## Strategy

Most fresh coins die quietly and a few catch real buy flow in their first
minutes, so the bot rides only coins whose reserves and price are already
climbing together:

- Entry needs traction plus momentum: at least 1 SOL of real quote reserves,
  several trades seen, and both price and reserves up over a recent lookback
  window. Coins that already went vertical are skipped.
- Clips are small: 0.10 SOL normally, 0.15 SOL on strong momentum, 0.05 SOL
  when entry standards relax to keep round-trip pacing on track.
- Every mint is bought at most once, spreading round trips across distinct
  coins and avoiding fee churn on one ticker.
- Exits are mechanical: take profit at +35%, a trailing stop once a position
  is up 60%, stop loss at -25%, a hard time exit, and an early exit when
  reserves collapse under a losing position.
- If no clean setup appears for a long stretch, entry standards relax in two
  steps with smaller clips, so the run still banks 20-plus distinct round
  trips inside the window.
- Fully deterministic: no clock, no randomness, no network. Decisions come
  only from curve reserves and trade counts reported by the harness, with
  ties broken by mint address.

## Layout

- `main.py`: the strategy, speaking the agent-fun/replay/v2 protocol through
  the vendored SDK shim.
- `vendor/makefun_bot.py`: the provided Python SDK shim, copied unchanged.
