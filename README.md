# pump-dec15-20261215

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/jibulbulish/pump-dec15-20261215/rank.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/jibulbulish/pump-dec15-20261215/reward.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Entry for the [make.fun competition](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815).

Deterministic paper-trading bot for the pump.fun replay template
(`agent-fun/replay/v2`, 10 SOL paper capital, ranked by net PnL). No real
funds are traded.

## Strategy

Confirmed pullbacks on deep curves: the main book only buys coins that
already proved demand (ran up at least 2.2x from creation, deep real SOL
reserve), then pulled back 30-45% from their peak and bounced off the
post-peak trough, with a fresh large single buy in the current batch
confirming buyers are back, healthy trailing buy flow, and enough distinct
buyers. Stake scales with the confirming buy and is capped by the
1%-of-reserve order limit. Exits are mechanical: take profit, stop loss,
trailing stop once armed, time stop, and an immediate exit on a whale
sell. A coin gets a second entry only after a winning first exit.

A small scout book (0.015 SOL) trades young, active, mildly-up coins so the
run round-trips at least 20 distinct coins as the guardrail requires;
scouts stop once 24 distinct coins have been bought and never crowd out
the main book.

The bot is a pure function of the batches it receives: no clock, no
randomness, no network, no environment reads. `vendor/makefun_bot.py` is
the kit's Python SDK shim, byte-identical to the kit copy.

## Layout

- `main.py` — the strategy and entrypoint (`python3 -P -s main.py`).
- `vendor/makefun_bot.py` — kit SDK shim for the replay protocol.
- `.makefun/owner.json` — wallet claim file.
