"""Pump.fun 6H paper bot: early-momentum sniper with fixed exits.

Strategy (deterministic, no randomness, no lookahead, no clock):
  * Entry: a newly created coin is watched from its CreateEvent. When, within
    ENTRY_WINDOW_SLOTS of creation, its mark price has risen at least
    ENTRY_RISE above its creation price and the curve already holds at least
    MIN_REAL_SOL of real SOL (real buyers are flowing in), buy a fixed stake
    (STAKE_LAMPORTS, capped by the harness size cap) -- up to two tranches
    per mint, topping up toward the stake while the momentum signal holds.
  * Exit (whole position, checked before any new entry each batch):
    - take profit at TAKE_PROFIT above cost,
    - stop loss at STOP_LOSS below cost,
    - trailing stop once up TRAIL_ARM: exit on a TRAIL_GIVEBACK pullback
      from the best value seen,
    - stale exit after MAX_HOLD_SLOTS unless the curve is near completion
      (real SOL >= RIDE_REAL_SOL), in which case the runner is held for the
      trailing stop / take profit only.
  * Mark price comes only from the curve's current virtual reserves
    (virtual_quote_reserves / virtual_token_reserves); position value is
    tokens * mark price, cost is the account's reported cost_lamports.
  * At most MAX_OPEN positions (the harness cap) and at most
    max_orders_per_batch orders per reply; sells go out at 10_000 bps
    slippage, buys at BUY_SLIPPAGE_BPS.

The harness speaks agent-fun/replay/v2 on stdin/stdout (see
vendor/makefun_bot.py, the kit's Python shim). A short run summary is also
written to $MAKEFUN_OUTPUT_DIR/entry.txt ($MAKEFUN_OUTPUT_DIR defaults to
/output) when the run ends; a failure to write it never fails the run.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line)

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL

# --- strategy parameters (all fixed constants; nothing is tuned per run) ---
STAKE_LAMPORTS = 200_000_000          # 0.20 SOL target size per coin
MIN_BUY_LAMPORTS = 5_000_000          # 0.005 SOL: smallest buy worth the tx fee
ENTRY_WINDOW_SLOTS = 900              # buy only in the first ~6 min of a coin
ENTRY_RISE = 0.12                     # mark price must be >= 12% above creation
MIN_REAL_SOL_LAMPORTS = 500_000_000   # curve must hold >= 0.5 SOL of real SOL
TAKE_PROFIT = 0.30                    # sell whole position at +30% vs cost
STOP_LOSS = 0.15                      # sell whole position at -15% vs cost
TRAIL_ARM = 0.20                      # trailing stop arms once value is +20% vs cost
TRAIL_GIVEBACK = 0.12                 # ... then exit on a 12% fall from the peak value
MAX_HOLD_SLOTS = 1200                 # stale exit after ~8 min held
MAX_TRANCHES = 2                      # at most two buys per mint (top-up while momentum holds)
RIDE_REAL_SOL_LAMPORTS = 60_000_000_000  # >= 60 SOL real: near completion, ride it
BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 10_000

INPUT_DIR = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
OUTPUT_DIR = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")

# mint -> {"created_slot": int, "created_price": float, "tranches": int,
#           "invested": int, "entry_slot": int, "peak_value": int}
coins = {}
stats = {"buys": 0, "sells": 0, "distinct_mints": set(), "batches": 0}


def mark_price(curve):
    """SOL per token from the curve's virtual reserves; 0 when unknown."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def position_value(state, mint, holding):
    price = mark_price(state.curves.get(mint))
    return holding.token_amount * price


def on_batch(state, batch):
    stats["batches"] += 1
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    orders = []

    # --- record new coins from this batch's CreateEvents (creation price) ---
    for e in batch["events"]:
        if e["event"] != "CreateEvent":
            continue
        mint = e["mint"]
        if mint in coins:
            continue
        vt = int(e["virtual_token_reserves"])
        vq = int(e["virtual_quote_reserves"])
        coins[mint] = {
            "created_slot": int(e["slot"]),
            "created_price": (vq / vt) if vt > 0 else 0.0,
            "tranches": 0,
            "invested": 0,
            "entry_slot": -1,
            "peak_value": 0,
        }

    # --- exits first: never hold a loser or a stale coin while opening new ones ---
    pending_sell = {
        p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"
    }
    for mint, holding in list(state.positions.items()):
        if mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        value = position_value(state, mint, holding)
        cost = holding.cost_lamports
        if cost <= 0 or value <= 0:
            continue
        info = coins.get(mint)
        if info is not None and value > info["peak_value"]:
            info["peak_value"] = value
        gain = value / cost - 1.0
        riding = (
            curve.real_quote_reserves >= RIDE_REAL_SOL_LAMPORTS
        )
        # Trailing stop: once the position is up TRAIL_ARM, bank it on a
        # TRAIL_GIVEBACK pullback from the best value seen so far.
        trailing = (
            info is not None
            and info["peak_value"] >= cost * (1.0 + TRAIL_ARM)
            and value < info["peak_value"] * (1.0 - TRAIL_GIVEBACK)
        )
        stale = (
            info is not None
            and info["entry_slot"] >= 0
            and state.slot - info["entry_slot"] > MAX_HOLD_SLOTS
            and not riding
        )
        if gain >= TAKE_PROFIT or gain <= -STOP_LOSS or trailing or stale:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
            stats["sells"] += 1
            stats["distinct_mints"].add(mint)

    # --- entries: early momentum on fresh coins, up to two tranches each ---
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    for e in batch["events"]:
        if len(orders) >= caps["max_orders_per_batch"] or slots_free <= 0:
            break
        if e["event"] not in ("CreateEvent", "TradeEvent"):
            continue
        mint = e["mint"]
        info = coins.get(mint)
        if info is None or info["tranches"] >= MAX_TRANCHES:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if state.slot - info["created_slot"] > ENTRY_WINDOW_SLOTS:
            continue
        if info["created_price"] <= 0:
            continue
        price = mark_price(curve)
        if price < info["created_price"] * (1.0 + ENTRY_RISE):
            continue
        if curve.real_quote_reserves < MIN_REAL_SOL_LAMPORTS:
            continue
        cap = state.max_buy_lamports(mint)
        if cap < MIN_BUY_LAMPORTS:
            continue
        # Top up toward the stake target; a later tranche only buys what is
        # still missing (the harness size cap is usually the binding limit).
        amount = min(cap, STAKE_LAMPORTS - info["invested"])
        if amount < MIN_BUY_LAMPORTS:
            continue
        if free < amount + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        info["tranches"] += 1
        info["invested"] += amount
        if info["entry_slot"] < 0:
            info["entry_slot"] = state.slot
        stats["buys"] += 1
        stats["distinct_mints"].add(mint)
        free -= amount + tx
        slots_free -= 1

    return orders


def on_done(state, done):
    """Write a short run summary to the output dir (best effort only)."""
    try:
        capital = int(state.hello["capital"]["lamports"])
        equity = state.cash
        for mint, holding in state.positions.items():
            equity += int(position_value(state, mint, holding))
        pnl = equity - capital
        lines = [
            "Pump.fun 6H paper bot -- run summary",
            "strategy: early-momentum entry (+12% in first 900 slots, >=0.5 SOL real),",
            "  0.20 SOL stake in up to 2 tranches, take profit +30%, stop loss -15%,",
            "  trailing stop (+20% arm, 12% giveback), stale exit 1200 slots,",
            "  ride near-completion curves (>=60 SOL real).",
            f"batches answered: {stats['batches']}",
            f"buys: {stats['buys']}",
            f"sells: {stats['sells']}",
            f"distinct mints traded: {len(stats['distinct_mints'])}",
            f"final cash lamports: {state.cash}",
            f"open positions: {len(state.positions)}",
            f"final equity lamports: {equity}",
            f"net pnl lamports: {pnl}",
            f"net pnl SOL: {pnl / LAMPORTS_PER_SOL:.6f}",
        ]
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        with open(os.path.join(OUTPUT_DIR, "entry.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as exc:  # noqa: BLE001 -- summary must never fail the run
        print(f"summary write failed: {exc}", file=sys.stderr)


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
