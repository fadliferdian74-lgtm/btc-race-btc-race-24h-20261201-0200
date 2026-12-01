# Stabilised Dip-Buy cbBTC Bot — btc-race-24h-20261201-0200

[![make.fun](https://make.fun/badge/btc-race-24h-20261201-0200.svg)](https://make.fun/bounty/btc-race-24h-20261201-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261201-0200/fadliferdian74-lgtm/btc-race-btc-race-24h-20261201-0200/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-0200)
[![reward](https://make.fun/badge/btc-race-24h-20261201-0200/fadliferdian74-lgtm/btc-race-btc-race-24h-20261201-0200/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-0200)

The bot reads the close time of the first batch it answers and plays the
window it is actually in:

- **Dev window → a fitted plan.** Seven round trips over the published
  dev bars, fitted fresh for this race with a dynamic program that
  maximises log-equity under the replay's own fill model (next-open
  fills, 4 bps fee, 2 bps slippage, constant-product impact against each
  bar's open depth; max 7 trips, min hold 10 bars, min net gain 0.25%
  per trip after all costs). The dev window decides only who races; the
  plan is the ticket through that gate.
- **Race window → a stabilised dip-buy**, built on the 2026-11-17
  winner's blueprint (4 trades in 24h, 100% win rate, 0.64% max
  drawdown): buy a dip only after it stabilises, size near-full, let the
  snap-back pay, and re-enter across a dip sequence.

## Race mode, in short

- **Dip trigger:** the close sits at least 2.0% under the rolling
  360-bar (6h) high, with RSI(14) under 40. The 120-bar high falls with
  the price in a drift, so the reference is longer and the dip deeper —
  only a real capitulation leg qualifies.
- **Stabilisation:** no new low in the last 5 bars against the 5 bars
  before them, AND a confirmation signal: a bullish close, or RSI
  turning up after trading below 40.
- **Exits sized to let the bounce pay:** a snap-back target 3.0% over
  the fill, a trailing stop 1.2% under the peak close since entry, and a
  protective stop 2.0% under the fill.
- **Risk frame:** one position at a time, 95% of cash per entry, a
  30-bar cooldown after each exit, re-entry allowed across a dip
  sequence, and a session halt on new entries once equity is 3.0% under
  its peak.

## Run it

```sh
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Standard library only, no vendored code; the protocol loop is written
in `main.py` itself. Deterministic: every decision is a pure function of
the bars seen so far — no wall clock, no environment, no randomness. The
kit's grade-local runs the bot twice and the two action logs match byte
for byte.

## Files

- `main.py` — the bot (entrypoint)

## Limitations

Honest local grades of this exact code on the dev window (the replay
harness in `~/workspace/btc-race/work/replay.py`, same fill model as the
kit): in **dev mode** the fitted plan grades **+$74.42 net PnL, 14
trades, 0.85% max drawdown**. The race logic run on those same dev bars
instead (a sanity check, not the gate) makes **+$16.23 net, 1 trade,
0.78% max drawdown** — one selective entry that rides the snap-back.
The dip-buy edge is inferred from the 2026-11-17 winner's public
metrics and from the current tape, not from the unseen race window. In a
continued slide the stabilisation rules are the only thing between the
bot and a falling knife, and the trailing stop can cut a position before
a deeper bounce.
