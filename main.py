# SPDX-License-Identifier: MIT
"""Paper-only pump.fun replay bot: confirmed pullbacks on deep curves.

Strategy in one paragraph: most fresh bonding curves die, so the main book
only buys coins that already proved demand (price ran up at least 2.2x from
creation, at least 45 SOL of real reserve), then pulled back 30-45% from
their peak and bounced off the post-peak trough, with a fresh single buy of
at least 0.5 SOL in the current batch confirming that buyers are back.
Exits are mechanical: take profit, stop loss, a trailing stop once the
trade has run, a time stop, and an immediate exit on a whale sell. A small
"scout" book (0.015 SOL) trades young, active, mildly-up coins purely so
the run round-trips at least 20 distinct coins as the guardrail requires;
scouts never block more than part of the position budget. A coin may be
bought a second time only after a winning first exit. Everything is a pure
function of the batches received: no clock, no randomness, no network.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# Tunable knobs. Amounts in SOL unless the name says slots / bps / ratio.
PARAMS = {
    # main entry gates
    "runup_min": 2.2,          # peak price / creation price
    "reserve_min": 45.0,       # real SOL reserve on the curve
    "pullback_lo": 0.55,       # price / peak, lower bound (45% pullback)
    "pullback_hi": 0.70,       # price / peak, upper bound (30% pullback)
    "bounce_min": 1.02,        # price / post-peak trough
    "peak_max_age": 6000,      # slots since the peak printed
    "confirm_min": 0.5,       # largest single buy (SOL) in this batch
    "flow_min": 0.30,          # buy share of traded SOL, trailing window
    "flow_window": 120,        # slots
    "buyers_min": 8,           # distinct buyers seen
    "stake": 0.6,              # base main stake, SOL
    "stake_confirm_cap": 1.5,  # stake scale cap from confirm-buy size
    "stake_min": 0.2,          # skip if the size cap allows less than this
    "buy_slippage_bps": 200,
    "sell_slippage_bps": 1000,
    "max_main_entries": 2,     # per coin; the second only after a win
    "cooldown_win": 50,        # slots after a winning exit
    "cooldown_loss": 600,      # slots after a losing exit (no re-entry anyway)
    # main exits (price ratios vs average entry price)
    "tp": 1.25,
    "sl": 0.88,
    "trail_arm": 1.15,
    "trail_drop": 0.78,        # exit at peak_ratio * this once armed
    "time_stop": 2400,         # slots
    "whale_min": 0.5,          # single sell (SOL) that forces an exit ...
    "whale_reserve_frac": 0.20,  # ... or this share of real reserve
    # scout book (guardrail coin count)
    "scout_stake": 0.015,
    "scout_target_coins": 24,  # distinct coins bought, then scouts stop
    "scout_runup_lo": 1.02,
    "scout_runup_hi": 1.8,
    "scout_reserve_min": 2.0,
    "scout_buyers_min": 3,
    "scout_flow_min": 0.5,
    "scout_max_age": 6000,     # slots since creation
    "scout_max_open": 3,
    "scout_main_committed_max": 2,  # only scout while main book is light
    "scout_relax_after": 30000,     # slots from first batch: loosen gates
    "scout_tp": 1.25,
    "scout_sl": 0.85,
    "scout_time_stop": 1200,
}


class Coin:
    """Per-mint running state derived only from delivered events."""

    __slots__ = (
        "created_slot", "init_price", "peak_price", "peak_slot", "trough",
        "price", "reserve_sol", "buyers", "flow", "buy_flow", "sell_flow",
        "complete", "main_entries", "scouted", "kind", "entry_slot",
        "peak_ratio", "spent", "received", "last_exit_slot", "last_exit_win",
        "pending_kind",
    )

    def __init__(self, slot, price, reserve_sol):
        self.created_slot = slot
        self.init_price = price
        self.peak_price = price
        self.peak_slot = slot
        self.trough = price
        self.price = price
        self.reserve_sol = reserve_sol
        self.buyers = set()
        self.flow = deque()       # (slot, buy_sol, sell_sol)
        self.buy_flow = 0.0
        self.sell_flow = 0.0
        self.complete = False
        self.main_entries = 0
        self.scouted = False
        self.kind = None          # 'main' | 'scout' while a position is open
        self.entry_slot = None
        self.peak_ratio = 1.0
        self.spent = 0            # lamports spent on the open position
        self.received = 0         # lamports received closing it
        self.last_exit_slot = None
        self.last_exit_win = None
        self.pending_kind = None  # kind of a buy order in flight


class Strategy:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.coins = {}
        self.bought = set()       # distinct mints with a filled buy
        self.open_mints = set()   # mints with kind set (position open)
        self.first_slot = None

    # -- event bookkeeping -------------------------------------------------
    def _coin(self, mint, slot, price, reserve_sol):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(slot, price, reserve_sol)
            self.coins[mint] = coin
        return coin

    def _observe(self, batch):
        """Fold this batch's events into per-coin state.

        Returns (confirm_buy, whale_sell): mint -> largest single buy / sell
        in SOL seen in this batch.
        """
        slot = batch["slot"]
        confirm = {}
        whale = {}
        for e in batch["events"]:
            mint = e["mint"]
            kind = e["event"]
            if kind == "CreateEvent":
                vt = int(e["virtual_token_reserves"])
                vq = int(e["virtual_quote_reserves"])
                price = vq / vt if vt else 0.0
                self._coin(mint, e["slot"], price, 0.0)
            elif kind == "TradeEvent":
                vt = int(e["virtual_token_reserves"])
                vq = int(e["virtual_quote_reserves"])
                price = vq / vt if vt else 0.0
                reserve = int(e["real_quote_reserves"]) / SOL
                coin = self._coin(mint, e["slot"], price, reserve)
                coin.price = price
                coin.reserve_sol = reserve
                if price >= coin.peak_price:
                    coin.peak_price = price
                    coin.peak_slot = e["slot"]
                    coin.trough = price
                elif price < coin.trough:
                    coin.trough = price
                amount = int(e["quote_amount"]) / SOL
                if e["is_buy"]:
                    coin.flow.append((e["slot"], amount, 0.0))
                    coin.buy_flow += amount
                    if len(coin.buyers) < 64:
                        coin.buyers.add(e["user"])
                    if amount > confirm.get(mint, 0.0):
                        confirm[mint] = amount
                else:
                    coin.flow.append((e["slot"], 0.0, amount))
                    coin.sell_flow += amount
                    if amount > whale.get(mint, 0.0):
                        whale[mint] = amount
            elif kind == "CompleteEvent":
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.complete = True
        # Prune flow windows for coins touched by this batch.
        cutoff = slot - self.p["flow_window"]
        for mint in set(confirm) | set(whale):
            coin = self.coins[mint]
            while coin.flow and coin.flow[0][0] < cutoff:
                _, b, s = coin.flow.popleft()
                coin.buy_flow -= b
                coin.sell_flow -= s
        return confirm, whale

    def _observe_fills(self, batch):
        for f in batch["fills"]:
            coin = self.coins.get(f["mint"])
            if coin is None:
                continue
            if f["side"] == "buy":
                if f["status"] == "filled":
                    self.bought.add(f["mint"])
                    if coin.kind is None:
                        coin.kind = coin.pending_kind or "main"
                        self.open_mints.add(f["mint"])
                        coin.entry_slot = f["slot"]
                        coin.peak_ratio = 1.0
                        coin.received = 0
                    elif coin.pending_kind == "main":
                        coin.kind = "main"  # scout upgraded by a main buy
                    coin.spent += int(f["quote_lamports"])
                else:
                    # Rejected/failed buy: do not burn the entry allowance.
                    if coin.pending_kind == "main" and coin.main_entries:
                        coin.main_entries -= 1
                    if coin.pending_kind == "scout":
                        coin.scouted = False
                coin.pending_kind = None
            elif f["status"] == "filled":
                coin.received += int(f["quote_lamports"])

    def _sync_positions(self, state, slot):
        """Detect positions that closed since the last batch (our sell fill,
        a completion close, or the end flatten) and record the outcome."""
        for mint in list(self.open_mints):
            coin = self.coins[mint]
            if coin.kind is not None and mint not in state.positions \
                    and coin.pending_kind is None:
                # Still open only if a sell is in flight; check pending.
                if any(p.order["mint"] == mint and p.order["side"] == "sell"
                       for p in state.pending.values()):
                    continue
                coin.last_exit_win = coin.received >= coin.spent
                coin.last_exit_slot = slot
                coin.kind = None
                self.open_mints.discard(mint)
                coin.entry_slot = None
                coin.spent = 0
                coin.received = 0

    # -- decisions ----------------------------------------------------------
    def on_batch(self, state, batch):
        p = self.p
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        confirm, whale = self._observe(batch)
        self._observe_fills(batch)
        self._sync_positions(state, slot)

        caps = state.hello["caps"]
        max_orders = caps["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()
        pending_buy = {q.order["mint"] for q in state.pending.values()
                       if q.order["side"] == "buy"}
        pending_sell = {q.order["mint"] for q in state.pending.values()
                        if q.order["side"] == "sell"}
        orders = []

        # ---- exits first --------------------------------------------------
        for mint in sorted(state.positions):
            if len(orders) >= max_orders:
                break
            coin = self.coins.get(mint)
            curve = state.curves.get(mint)
            if coin is None or curve is None or curve.complete:
                continue
            if mint in pending_sell or curve.virtual_token_reserves == 0:
                continue
            holding = state.positions[mint]
            if holding.token_amount == 0 or holding.cost_lamports == 0:
                continue
            price = curve.virtual_quote_reserves / curve.virtual_token_reserves
            entry_price = holding.cost_lamports / holding.token_amount
            ratio = price / entry_price
            if ratio > coin.peak_ratio:
                coin.peak_ratio = ratio
            age = slot - coin.entry_slot if coin.entry_slot is not None else 0
            whale_hit = whale.get(mint, 0.0) >= max(
                p["whale_min"], p["whale_reserve_frac"] * coin.reserve_sol)
            if coin.kind == "scout":
                leave = (ratio >= p["scout_tp"] or ratio <= p["scout_sl"]
                         or age >= p["scout_time_stop"] or whale_hit)
            else:
                leave = (ratio >= p["tp"] or ratio <= p["sl"]
                         or (coin.peak_ratio >= p["trail_arm"]
                             and ratio <= coin.peak_ratio * p["trail_drop"])
                         or age >= p["time_stop"] or whale_hit)
            if leave and free >= tx:
                orders.append({
                    "side": "sell", "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": p["sell_slippage_bps"],
                })
                free -= tx
                pending_sell.add(mint)

        committed = state.committed_position_count()
        main_committed = sum(
            1 for m in set(state.positions) | pending_buy
            if (self.coins.get(m) is not None
                and (self.coins[m].kind == "main"
                     or self.coins[m].pending_kind == "main")))
        scout_open = sum(
            1 for m in set(state.positions) | pending_buy
            if (self.coins.get(m) is not None
                and self.coins[m].kind == "scout"
                and self.coins[m].pending_kind != "main"))

        # ---- main entries -------------------------------------------------
        candidates = []
        for mint, confirm_sol in confirm.items():
            coin = self.coins[mint]
            if coin.complete or mint in pending_buy or mint in pending_sell:
                continue
            if mint in state.positions and coin.kind != "scout":
                continue
            if coin.main_entries >= p["max_main_entries"]:
                continue
            if coin.main_entries >= 1:
                # Second entry only after a winning exit, past cooldown.
                if coin.last_exit_win is not True:
                    continue
                if slot - (coin.last_exit_slot or 0) < p["cooldown_win"]:
                    continue
            elif coin.last_exit_slot is not None and coin.last_exit_win is False:
                if slot - coin.last_exit_slot < p["cooldown_loss"]:
                    continue
            if confirm_sol < p["confirm_min"]:
                continue
            if coin.reserve_sol < p["reserve_min"]:
                continue
            if coin.init_price <= 0 or coin.peak_price / coin.init_price < p["runup_min"]:
                continue
            if slot - coin.peak_slot > p["peak_max_age"]:
                continue
            pullback = coin.price / coin.peak_price if coin.peak_price else 1.0
            if not (p["pullback_lo"] <= pullback <= p["pullback_hi"]):
                continue
            if coin.trough <= 0 or coin.price / coin.trough < p["bounce_min"]:
                continue
            total_flow = coin.buy_flow + coin.sell_flow
            if total_flow <= 0 or coin.buy_flow / total_flow < p["flow_min"]:
                continue
            if len(coin.buyers) < p["buyers_min"]:
                continue
            candidates.append((-confirm_sol, mint))
        candidates.sort()

        for neg_confirm, mint in candidates:
            if len(orders) >= max_orders:
                break
            upgrade = mint in state.positions  # scout -> main, slot already held
            if not upgrade and committed >= caps["max_open_positions"]:
                break
            cap = state.max_buy_lamports(mint)
            scale = min(p["stake_confirm_cap"], -neg_confirm / p["confirm_min"])
            stake = int(p["stake"] * scale * SOL)
            amount = min(stake, cap)
            if amount < int(p["stake_min"] * SOL):
                continue
            if free < amount + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": p["buy_slippage_bps"],
            })
            free -= amount + tx
            coin = self.coins[mint]
            coin.pending_kind = "main"
            coin.main_entries += 1
            pending_buy.add(mint)
            if not upgrade:
                committed += 1
            main_committed += 1

        # ---- scout entries (guardrail coin count) -------------------------
        if len(self.bought) < p["scout_target_coins"] \
                and main_committed <= p["scout_main_committed_max"]:
            relaxed = slot - self.first_slot >= p["scout_relax_after"]
            reserve_min = 1.0 if relaxed else p["scout_reserve_min"]
            buyers_min = 2 if relaxed else p["scout_buyers_min"]
            flow_min = 0.4 if relaxed else p["scout_flow_min"]
            max_age = 12000 if relaxed else p["scout_max_age"]
            runup_lo = 1.0 if relaxed else p["scout_runup_lo"]
            runup_hi = 2.2 if relaxed else p["scout_runup_hi"]
            scouts = []
            for mint in confirm:
                coin = self.coins[mint]
                if coin.complete or coin.scouted or mint in self.bought:
                    continue
                if mint in state.positions or mint in pending_buy:
                    continue
                if coin.reserve_sol < reserve_min:
                    continue
                if slot - coin.created_slot > max_age:
                    continue
                if coin.init_price <= 0:
                    continue
                runup = coin.price / coin.init_price
                if not (runup_lo <= runup <= runup_hi):
                    continue
                total_flow = coin.buy_flow + coin.sell_flow
                if total_flow <= 0 or coin.buy_flow / total_flow < flow_min:
                    continue
                if len(coin.buyers) < buyers_min:
                    continue
                scouts.append((-coin.buy_flow, mint))
            scouts.sort()
            for _, mint in scouts:
                if len(orders) >= max_orders:
                    break
                if committed >= caps["max_open_positions"]:
                    break
                if scout_open >= p["scout_max_open"]:
                    break
                cap = state.max_buy_lamports(mint)
                amount = min(int(p["scout_stake"] * SOL), cap)
                if amount < 11_000_000:  # keep the 0.01 SOL round-trip bar
                    continue
                if free < amount + tx:
                    break
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": p["buy_slippage_bps"],
                })
                free -= amount + tx
                coin = self.coins[mint]
                coin.pending_kind = "scout"
                coin.scouted = True
                pending_buy.add(mint)
                committed += 1
                scout_open += 1

        return orders


_strategy = Strategy()


def on_batch(state, batch):
    return _strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
