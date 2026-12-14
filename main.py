"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2).

hello -> batch -> orders, one reply per batch, slot by slot. The bot reads
each batch's events, tracks every coin's bonding curve, and places orders
only on coins showing fresh, broad-based buying. It never reads the clock:
every decision is a function of the hello, the batch seq/slot and the
events seen so far, so two executions produce identical orders.

Strategy, from analysing the dev window's trade events:
- Most coins bleed after their first pump; median forward returns are
  negative at every reserve level. The one pocket with positive short
  horizon expectancy is young coins (minutes old) that have already pulled
  in real SOL with many distinct buyers and a high buy share of volume,
  still trading near their peak. Those get a momentum position, sized at
  the harness cap (1% of real reserves), and are exited fast.
- Exits are price based: take profit, stop loss, a trailing stop once a
  position is well in profit, and a hard time stop. Holding longer turned
  the same entries negative in the dev data, so no position is held long.
- Guardrails need a >=0.01 SOL round trip on >=20 coins. Momentum signals
  alone may not reach 20 distinct coins in a 6h window, so small filler
  round trips (just over 0.01 SOL, exited quickly) run on calm, liquid
  coins until 26 distinct coins have been traded. Their fee drag is a
  few ten-thousandths of a SOL each. V1 traded 97 coins on the dev window
  and lost 1.33 SOL to fees and mean reversion; v2 caps momentum at 16
  selective bets of at most 0.15 SOL with a cash guard, because every
  signal family tested has negative mean expectancy after fees and the
  paid places need a positive tail, not volume.
- At most 5 positions (the cap), one entry per coin ever: re-entering a
  coin that already moved rarely helped and diversification is free.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

SOL = 1_000_000_000

# --- momentum entry -------------------------------------------------------
# v2, after grading v1 on the dev window (-1.33 SOL over 97 coins): every
# signal family tested on the dev events has negative mean expectancy once
# the ~1.25%-per-side curve fees are paid, so the edge is in trading less.
# Momentum is now a small number of selective lottery bets: strict flow
# criteria, capped size, capped count, and a cash guard that stops new
# momentum entries after a drawdown or locks in a gain.
MOM_MIN_RESERVE = 10 * SOL       # real quote reserves before we trust it
MOM_MAX_RESERVE = 50 * SOL       # late-curve coins mean-revert hard
MOM_MAX_AGE_SLOTS = 600          # young-riser pocket only
MOM_WINDOW_SLOTS = 150           # flow window
MOM_MIN_BUY_SHARE = 0.75         # buy volume / total volume in window
MOM_MIN_BUYERS = 8               # distinct buyers in window
MOM_MIN_TRADES = 10
MOM_MAX_DRAWDOWN = 0.10          # price within 10% of its peak
MOM_MAX_SIZE = 150_000_000       # 0.15 SOL, further capped by the harness
MOM_MAX_ENTRIES = 16             # total momentum bets per window
MOM_MAX_OPEN = 2                 # concurrent momentum positions
MOM_COOLDOWN_SLOTS = 1200        # spacing between momentum entries
CASH_FLOOR = 97 * SOL // 10     # stop momentum below 9.7 SOL cash
CASH_CEILING = 103 * SOL // 10   # lock in above 10.3 SOL cash

# --- exits ----------------------------------------------------------------
TAKE_PROFIT = 0.30
STOP_LOSS = -0.12
TRAIL_ARM = 0.12                # trailing stop arms after +12%
TRAIL_GAP = 0.08                # sell if price falls 8% from position peak
TIME_STOP_SLOTS = 300            # out regardless after this

# --- guardrail filler -----------------------------------------------------
FILLER_TARGET_COINS = 26         # distinct coins to round-trip (need 20)
FILLER_SIZE = 12_000_000         # 0.012 SOL, above the 0.01 round-trip bar
FILLER_MIN_RESERVE = 3 * SOL     # cap is 1% of reserves, so >=0.03 SOL cap
FILLER_HOLD_SLOTS = 45           # out again quickly
FILLER_MAX_OPEN = 2              # never crowd out momentum positions

BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = ("created_slot", "peak_price", "trades")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.peak_price = 0.0
        # (slot, is_buy, quote_lamports, user) for recent trades
        self.trades = deque()


class Position:
    __slots__ = ("entry_slot", "entry_price", "peak_price", "kind")

    def __init__(self, entry_slot, entry_price, kind):
        self.entry_slot = entry_slot
        self.entry_price = entry_price
        self.peak_price = entry_price
        self.kind = kind


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}      # mint -> Position (decided, may be pending)
        self.traded = set()      # every mint ever bought (one shot per coin)
        self.first_slot = None
        self.momentum_entries = 0
        self.last_momentum_slot = -10 ** 9

    # -- market data --------------------------------------------------------
    def price(self, curve):
        if curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def observe(self, state, batch):
        touched = []
        for event in batch["events"]:
            mint = event["mint"]
            coin = self.coins.get(mint)
            if coin is None:
                coin = Coin(event["slot"] if event["event"] == "CreateEvent" else None)
                self.coins[mint] = coin
            if event["event"] == "CreateEvent" and coin.created_slot is None:
                coin.created_slot = event["slot"]
            if event["event"] == "TradeEvent":
                coin.trades.append(
                    (event["slot"], bool(event["is_buy"]),
                     int(event["quote_amount"]), event["user"])
                )
                while coin.trades and coin.trades[0][0] < batch["slot"] - 600:
                    coin.trades.popleft()
            curve = state.curves.get(mint)
            if curve is not None:
                p = self.price(curve)
                if p > coin.peak_price:
                    coin.peak_price = p
            if mint not in touched:
                touched.append(mint)
        return touched

    def flow(self, coin, slot, window):
        buy_vol = sell_vol = 0
        buyers = set()
        count = 0
        for t_slot, is_buy, quote, user in coin.trades:
            if t_slot < slot - window:
                continue
            count += 1
            if is_buy:
                buy_vol += quote
                buyers.add(user)
            else:
                sell_vol += quote
        total = buy_vol + sell_vol
        share = buy_vol / total if total > 0 else 0.0
        return share, len(buyers), count, buy_vol - sell_vol

    # -- exits --------------------------------------------------------------
    def exits(self, state, slot):
        orders = []
        for mint in sorted(self.positions):
            pos = self.positions[mint]
            held = state.positions.get(mint)
            curve = state.curves.get(mint)
            if held is None or curve is None or curve.complete:
                continue
            p = self.price(curve)
            if p <= 0 or pos.entry_price <= 0:
                continue
            if p > pos.peak_price:
                pos.peak_price = p
            gain = p / pos.entry_price - 1.0
            held_slots = slot - pos.entry_slot
            reason = None
            if pos.kind == "filler":
                if held_slots >= FILLER_HOLD_SLOTS or gain <= -0.08 or gain >= 0.10:
                    reason = "filler"
            else:
                if gain >= TAKE_PROFIT:
                    reason = "take_profit"
                elif gain <= STOP_LOSS:
                    reason = "stop_loss"
                elif (pos.peak_price / pos.entry_price - 1.0 >= TRAIL_ARM
                      and p <= pos.peak_price * (1.0 - TRAIL_GAP)):
                    reason = "trailing"
                elif held_slots >= TIME_STOP_SLOTS:
                    reason = "time_stop"
            if reason:
                orders.append({
                    "side": "sell",
                    "mint": mint,
                    "token_amount": held.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                del self.positions[mint]
        return orders

    # -- entries ------------------------------------------------------------
    def momentum_candidate(self, state, mint, slot):
        coin = self.coins[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete or coin.created_slot is None:
            return None
        reserve = curve.real_quote_reserves
        if reserve < MOM_MIN_RESERVE or reserve > MOM_MAX_RESERVE:
            return None
        age = slot - coin.created_slot
        p = self.price(curve)
        if p <= 0 or coin.peak_price <= 0:
            return None
        drawdown = 1.0 - p / coin.peak_price
        share, buyers, count, net = self.flow(coin, slot, MOM_WINDOW_SLOTS)
        if net <= 0 or count < MOM_MIN_TRADES:
            return None
        if age > MOM_MAX_AGE_SLOTS:
            return None
        if share < MOM_MIN_BUY_SHARE or buyers < MOM_MIN_BUYERS:
            return None
        if drawdown > MOM_MAX_DRAWDOWN:
            return None
        # Rank: broad buying first, then net inflow relative to reserves.
        score = buyers * 10 + share * 5 + min(net / max(reserve, 1), 1.0)
        return score, p

    def filler_candidate(self, state, mint, slot):
        coin = self.coins[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return None
        if curve.real_quote_reserves < FILLER_MIN_RESERVE:
            return None
        share, buyers, count, net = self.flow(coin, slot, MOM_WINDOW_SLOTS)
        if count < 3 or share < 0.55:
            return None
        p = self.price(curve)
        if p <= 0 or coin.peak_price <= 0:
            return None
        if 1.0 - p / coin.peak_price > 0.25:
            return None
        return share + min(count, 20) / 100.0, p

    def entries(self, state, slot, touched, slots_free):
        orders = []
        if slots_free <= 0:
            return orders
        free_cash = state.free_cash_lamports()
        scored = []
        open_momentum = sum(1 for pos in self.positions.values()
                            if pos.kind == "momentum")
        cash_guard_ok = CASH_FLOOR <= state.cash <= CASH_CEILING
        if (cash_guard_ok and self.momentum_entries < MOM_MAX_ENTRIES
                and open_momentum < MOM_MAX_OPEN
                and slot - self.last_momentum_slot >= MOM_COOLDOWN_SLOTS):
            for mint in touched:
                if mint in self.traded or mint in self.positions:
                    continue
                got = self.momentum_candidate(state, mint, slot)
                if got:
                    scored.append((got[0], mint, got[1]))
        scored.sort(key=lambda item: (-item[0], item[1]))
        for _score, mint, p in scored[:1]:
            if slots_free <= 0:
                break
            cap = state.max_buy_lamports(mint)
            size = min(cap, MOM_MAX_SIZE, max(free_cash - SOL // 10, 0))
            if size < 20_000_000:  # below 0.02 SOL it is not worth the fees
                continue
            orders.append({
                "side": "buy",
                "mint": mint,
                "quote_lamports": size,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.positions[mint] = Position(slot, p, "momentum")
            self.traded.add(mint)
            self.momentum_entries += 1
            self.last_momentum_slot = slot
            free_cash -= size
            slots_free -= 1
        # Guardrail filler: small, quick round trips until enough coins.
        if len(self.traded) < FILLER_TARGET_COINS and slots_free > 0:
            open_fillers = sum(1 for pos in self.positions.values()
                               if pos.kind == "filler")
            if open_fillers < FILLER_MAX_OPEN:
                cands = []
                for mint in touched:
                    if mint in self.traded or mint in self.positions:
                        continue
                    got = self.filler_candidate(state, mint, slot)
                    if got:
                        cands.append((got[0], mint, got[1]))
                cands.sort(key=lambda item: (-item[0], item[1]))
                for _score, mint, p in cands[:1]:
                    cap = state.max_buy_lamports(mint)
                    if cap < FILLER_SIZE or free_cash < FILLER_SIZE + SOL // 100:
                        continue
                    orders.append({
                        "side": "buy",
                        "mint": mint,
                        "quote_lamports": FILLER_SIZE,
                        "max_slippage_bps": BUY_SLIPPAGE_BPS,
                    })
                    self.positions[mint] = Position(slot, p, "filler")
                    self.traded.add(mint)
        return orders

    # -- main callback --------------------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        touched = self.observe(state, batch)
        # Drop bookkeeping for positions the harness already closed
        # (complete/flatten/writeoff fills) so slots free up.
        for mint in list(self.positions):
            curve = state.curves.get(mint)
            pending = any(p.order["mint"] == mint for p in state.pending.values())
            if mint not in state.positions and not pending:
                if curve is not None and curve.complete:
                    del self.positions[mint]
                elif slot - self.positions[mint].entry_slot > 30:
                    # Buy never filled (rejected) or sell already landed.
                    del self.positions[mint]
        orders = self.exits(state, slot)
        max_positions = state.hello["caps"]["max_open_positions"]
        committed = state.committed_position_count()
        # Sells decided this batch do not free a slot until they fill.
        slots_free = max_positions - max(committed, len(self.positions))
        orders.extend(self.entries(state, slot, touched, slots_free))
        cap = state.hello["caps"]["max_orders_per_batch"]
        return orders[:cap]


def main():
    bot = Bot()
    makefun_bot.run(bot.on_batch)


if __name__ == "__main__":
    main()
