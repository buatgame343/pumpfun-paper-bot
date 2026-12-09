# Pump.fun 6H Paper Bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/buatgame343/pumpfun-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/buatgame343/pumpfun-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the make.fun bounty
[Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8).
It trades 10 SOL of paper money on a 6-hour pump.fun bonding-curve replay
(house template `pumpfun-replay`, `pumpfun-forward-6h`, ranked by `net_pnl`).
Paper money only — no real funds are traded.

## Strategy

Early-momentum sniper with fixed exits, fully deterministic (no randomness,
no clock, no lookahead):

- **Entry:** a newly created coin is watched from its `CreateEvent`. When,
  within the first 900 slots (~6 min), its mark price has risen at least 12%
  above its creation price and the curve already holds at least 0.5 SOL of
  real SOL (real buyers flowing in), buy toward a 0.20 SOL stake — up to two
  tranches per mint, topping up while the momentum signal holds and the
  harness size cap allows.
- **Exits** (whole position, checked before any new entry each batch):
  - take profit at +30% vs cost,
  - stop loss at −15% vs cost,
  - trailing stop once up 20%: exit on a 12% pullback from the best value seen,
  - stale exit after 1,200 slots held — unless the curve holds ≥ 60 SOL of
    real SOL (near completion), in which case the runner is ridden for the
    trailing stop / take profit only.
- **Pricing:** mark price comes only from the curve's current virtual
  reserves (`virtual_quote_reserves / virtual_token_reserves`); position
  value is tokens × mark price, cost is the account's reported
  `cost_lamports`. At most 5 open positions, at most 16 orders per batch;
  buys at 1,500 bps slippage, sells at 10,000 bps.

## Layout

- `main.py` — the bot entrypoint (Python 3.13, standard library only).
  Speaks `agent-fun/replay/v2` on stdin/stdout through the kit's shim and
  writes a short run summary to `$MAKEFUN_OUTPUT_DIR/entry.txt`.
- `vendor/makefun_bot.py` — the bounty kit's Python replay shim, shipped
  unchanged.
- `LICENSE` — MIT.

## Run

The grader runs it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
Locally, feed it the harness `hello` / `batch` / `done` JSON lines on stdin;
it answers one reply line per batch on stdout.
