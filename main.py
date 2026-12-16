# SPDX-License-Identifier: MIT
"""Pump.fun 6H Paper Sprint bot — fresh strategy, Python stdlib only.

Idea (written from scratch for this sprint): most new memecoins die quietly,
so capital preservation comes first and only *confirmed* early momentum is
bought only after a 15-45% pullback from its peak (buying strength at the
peak proved to be exit liquidity in dev replay), in small size, with
staged profit-taking.

Entry requires, all at once:
  * real quote reserves in a liquid-but-not-extended band (the harness caps
    an order at 1% of real reserves, so reserves also bound our size),
  * broad participation (many distinct buyers, creator not dominant),
  * recent order flow strongly buy-skewed with no single whale dominating,
  * price already lifting versus ~100 slots ago but not yet parabolic
    versus its launch price.

Exits are mechanical: hard stop, staged take-profits, a trailing stop once
a trade has worked, a flow-reversal exit, inactivity and time stops.
Position size is 0.024-0.045 SOL against 10 SOL capital, at most 5 open
(harness cap), one entry per coin ever — no revenge re-entries. If the
20-coin guardrail is still unmet deep into the window, entry thresholds
relax in steps (flow must still be positive); if equity draws down hard,
size halves and then new entries stop.

Deterministic: no clock, no randomness, no environment reads; iteration
order follows insertion order / explicit sorts only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing / risk ---------------------------------------------------------
BASE_SIZE = 24_000_000          # 0.024 SOL
MAX_SIZE = 45_000_000           # 0.045 SOL
MIN_SIZE = 15_000_000           # 0.015 SOL (guardrail round-trip is 0.01)
BUY_SLIPPAGE_BPS = 800
SELL_SLIPPAGE_BPS = 1_200
STOP_SLIPPAGE_BPS = 2_500

# --- entry filters ---------------------------------------------------------
MIN_REAL_QUOTE = 4 * SOL
MAX_REAL_QUOTE = 60 * SOL
MIN_AGE_SLOTS = 20
MAX_AGE_SLOTS = 8_000
MIN_TRADES = 40
MIN_UNIQUE_BUYERS = 18
FLOW_WINDOW = 150               # slots of order flow examined
MIN_FLOW_BUYS = 8
MIN_FLOW_BUYERS = 6
FLOW_RATIO = 1.6                # recent buy SOL >= ratio * recent sell SOL
MAX_CREATOR_SHARE = 0.35
MAX_WHALE_SHARE = 0.60          # largest recent buy / recent buy SOL
MAX_LAUNCH_MULTIPLE = 4.5       # price vs launch price ceiling
MOMENTUM_LOOKBACK = 100         # slots
MOMENTUM_MIN = 1.06             # price vs lookback price floor
PULLBACK_MIN = 0.15              # required dip below peak price
MIN_SCORE = 0.0                 # minimum candidate score to enter
PULLBACK_MAX = 0.45             # deepest dip still bought

# --- exits -----------------------------------------------------------------
STOP_PCT = -0.14
TP1_PCT, TP1_FRACTION = 0.30, 0.50
TP2_PCT, TP2_FRACTION = 0.70, 0.50   # of what remains after TP1
TRAIL_ARM_PCT = 0.18
TRAIL_GIVEBACK = 0.16           # sell all if price falls this far off peak
TIME_STOP_SLOTS = 900         # flat-ish trades are closed here
HARD_TIME_SLOTS = 2_400
INACTIVITY_SLOTS = 600

# --- guardrail pacing ------------------------------------------------------
GUARDRAIL_MINTS = 20
RELAX1_AFTER_SLOTS = 30_000     # ~3.3h in: loosen if guardrail unmet
RELAX2_AFTER_SLOTS = 45_000     # ~5h in: loosen further
DRAWDOWN_HALVE = 0.92           # equity / starting capital
DRAWDOWN_HALT = 0.86


class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "launch_price", "last_price",
        "peak_price", "trades", "buyers", "creator_buy_sol", "total_buy_sol",
        "flow", "prices", "last_trade_slot", "entered", "entry_slot",
        "entry_price", "entry_peak", "tp_stage",
    )

    def __init__(self, mint, slot, creator, price):
        self.mint = mint
        self.created_slot = slot
        self.creator = creator
        self.launch_price = price
        self.last_price = price
        self.peak_price = price
        self.trades = 0
        self.buyers = set()
        self.creator_buy_sol = 0
        self.total_buy_sol = 0
        self.flow = deque()     # (slot, is_buy, sol_lamports, user)
        self.prices = deque()   # (slot, price)
        self.last_trade_slot = slot
        self.entered = False
        self.entry_slot = None
        self.entry_price = None
        self.entry_peak = None
        self.tp_stage = 0


coins = {}
first_slot = None
starting_capital = None


def _price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _observe(state, batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e["mint"]
        curve = state.curves.get(mint)
        price = _price(curve)
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins and price:
                coins[mint] = Coin(mint, e["slot"], e.get("creator"), price)
            continue
        coin = coins.get(mint)
        if coin is None:
            if price is None:
                continue
            coin = Coin(mint, e["slot"], e.get("creator"), price)
            coins[mint] = coin
        if price:
            coin.last_price = price
            if price > coin.peak_price:
                coin.peak_price = price
            coin.prices.append((e["slot"], price))
            while coin.prices and coin.prices[0][0] < slot - 600:
                coin.prices.popleft()
        if kind == "TradeEvent":
            coin.trades += 1
            coin.last_trade_slot = e["slot"]
            sol = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            is_buy = bool(e.get("is_buy"))
            user = e.get("user")
            coin.flow.append((e["slot"], is_buy, sol, user))
            while coin.flow and coin.flow[0][0] < slot - FLOW_WINDOW:
                coin.flow.popleft()
            if is_buy:
                coin.total_buy_sol += sol
                if user:
                    coin.buyers.add(user)
                    if user == coin.creator:
                        coin.creator_buy_sol += sol


def _flow_stats(coin, slot):
    buy_sol = sell_sol = 0
    buys = 0
    buyers = set()
    biggest_buy = 0
    for fslot, is_buy, sol, user in coin.flow:
        if fslot < slot - FLOW_WINDOW:
            continue
        if is_buy:
            buy_sol += sol
            buys += 1
            if user:
                buyers.add(user)
            if sol > biggest_buy:
                biggest_buy = sol
        else:
            sell_sol += sol
    return buy_sol, sell_sol, buys, len(buyers), biggest_buy


def _lookback_price(coin, slot):
    target = slot - MOMENTUM_LOOKBACK
    chosen = None
    for pslot, price in coin.prices:
        if pslot <= target:
            chosen = price
        else:
            break
    return chosen


def _equity(state):
    total = state.cash
    for mint, holding in state.positions.items():
        price = _price(state.curves.get(mint))
        if price:
            total += int(holding.token_amount * price)
    return total


def _exit_orders(state, batch, pending_mints, budget):
    orders = []
    slot = batch["slot"]
    for mint in sorted(state.positions):
        if len(orders) >= budget:
            break
        if mint in pending_mints:
            continue
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        holding = state.positions[mint]
        if holding.token_amount <= 0:
            continue
        price = _price(curve)
        if not price:
            continue
        if coin.entry_price is None:
            coin.entry_price = holding.cost_lamports / holding.token_amount
            coin.entry_slot = slot
            coin.entry_peak = price
        if price > coin.entry_peak:
            coin.entry_peak = price
        pnl = price / coin.entry_price - 1.0
        held = slot - (coin.entry_slot or slot)
        buy_sol, sell_sol, _, _, _ = _flow_stats(coin, slot)

        fraction = None
        slippage = SELL_SLIPPAGE_BPS
        if pnl <= STOP_PCT:
            fraction, slippage = 1.0, STOP_SLIPPAGE_BPS
        elif coin.entry_peak / coin.entry_price - 1.0 >= TRAIL_ARM_PCT and \
                price <= coin.entry_peak * (1.0 - TRAIL_GIVEBACK):
            fraction, slippage = 1.0, STOP_SLIPPAGE_BPS
        elif sell_sol > 2.0 * buy_sol and sell_sol >= SOL // 2 and pnl < TP1_PCT:
            fraction = 1.0                      # flow has flipped against us
        elif slot - coin.last_trade_slot >= INACTIVITY_SLOTS:
            fraction = 1.0
        elif held >= HARD_TIME_SLOTS:
            fraction = 1.0
        elif held >= TIME_STOP_SLOTS and pnl < 0.10:
            fraction = 1.0
        elif coin.tp_stage == 0 and pnl >= TP1_PCT:
            fraction = TP1_FRACTION
            coin.tp_stage = 1
        elif coin.tp_stage == 1 and pnl >= TP2_PCT:
            fraction = TP2_FRACTION
            coin.tp_stage = 2
        if fraction is None:
            continue
        amount = int(holding.token_amount * fraction)
        if amount <= 0:
            continue
        if fraction >= 1.0:
            amount = holding.token_amount
        orders.append({
            "side": "sell", "mint": mint, "token_amount": amount,
            "max_slippage_bps": slippage,
        })
        pending_mints.add(mint)
    return orders


def _entry_orders(state, batch, pending_mints, budget):
    orders = []
    slot = batch["slot"]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_open = caps["max_open_positions"] - state.committed_position_count()

    entered = sum(1 for c in coins.values() if c.entered)
    elapsed = slot - (first_slot if first_slot is not None else slot)
    relax = 0
    if entered < GUARDRAIL_MINTS and elapsed >= RELAX2_AFTER_SLOTS:
        relax = 2
    elif entered < GUARDRAIL_MINTS and elapsed >= RELAX1_AFTER_SLOTS:
        relax = 1

    equity_ratio = 1.0
    if starting_capital:
        equity_ratio = _equity(state) / starting_capital
    if equity_ratio <= DRAWDOWN_HALT and relax == 0:
        return orders
    size_cap = MAX_SIZE if equity_ratio > DRAWDOWN_HALVE else BASE_SIZE

    min_real = MIN_REAL_QUOTE if relax == 0 else (3 * SOL // 2 if relax == 1 else SOL)
    min_trades = MIN_TRADES if relax == 0 else (16 if relax == 1 else 10)
    min_buyers = MIN_UNIQUE_BUYERS if relax == 0 else (8 if relax == 1 else 5)
    flow_ratio = FLOW_RATIO if relax == 0 else (1.35 if relax == 1 else 1.15)
    pullback_min = PULLBACK_MIN if relax == 0 else (0.08 if relax == 1 else 0.0)
    pullback_max = PULLBACK_MAX if relax == 0 else 0.55

    # Only coins touched by this batch can newly qualify; keep it cheap and
    # deterministic by scanning batch mints in event order, de-duplicated.
    seen = []
    seen_set = set()
    for e in batch["events"]:
        if e["mint"] not in seen_set:
            seen_set.add(e["mint"])
            seen.append(e["mint"])

    candidates = []
    for mint in seen:
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        if coin.entered or mint in state.positions or mint in pending_mints:
            continue
        age = slot - coin.created_slot
        if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
            continue
        if not (min_real <= curve.real_quote_reserves <= MAX_REAL_QUOTE):
            continue
        if coin.trades < min_trades or len(coin.buyers) < min_buyers:
            continue
        if coin.total_buy_sol > 0 and \
                coin.creator_buy_sol / coin.total_buy_sol > MAX_CREATOR_SHARE:
            continue
        price = _price(curve)
        if not price or not coin.launch_price:
            continue
        if price / coin.launch_price > MAX_LAUNCH_MULTIPLE:
            continue
        pullback = 1.0 - price / coin.peak_price if coin.peak_price else 0.0
        if pullback < pullback_min or pullback > pullback_max:
            continue
        buy_sol, sell_sol, buys, flow_buyers, biggest = _flow_stats(coin, slot)
        if buys < MIN_FLOW_BUYS or flow_buyers < MIN_FLOW_BUYERS:
            continue
        if buy_sol < flow_ratio * sell_sol + SOL // 4:
            continue
        if buy_sol > 0 and biggest / buy_sol > MAX_WHALE_SHARE:
            continue
        lookback = _lookback_price(coin, slot)
        if lookback and price < lookback * MOMENTUM_MIN:
            continue
        cap = state.max_buy_lamports(mint)
        if cap < MIN_SIZE:
            continue
        # Score: flow strength + breadth + reserve depth, all bounded.
        score = min(buy_sol / (3 * SOL), 1.0) + min(len(coin.buyers) / 40.0, 1.0) \
            + min(curve.real_quote_reserves / (20 * SOL), 1.0)
        if score >= MIN_SCORE:
            candidates.append((-score, mint, cap))

    candidates.sort()
    for _neg_score, mint, cap in candidates:
        if len(orders) >= budget or slots_open <= 0:
            break
        score = -_neg_score
        wanted = BASE_SIZE + int((size_cap - BASE_SIZE) * min(score / 3.0, 1.0))
        amount = min(cap, wanted)
        if amount < MIN_SIZE or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        coins[mint].entered = True
        coins[mint].entry_slot = slot
        free -= amount + tx
        slots_open -= 1
    return orders


def on_batch(state, batch):
    global first_slot, starting_capital
    if first_slot is None:
        first_slot = batch["slot"]
        starting_capital = int(state.hello["capital"]["lamports"])
    _observe(state, batch)
    budget = state.hello["caps"]["max_orders_per_batch"]
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = _exit_orders(state, batch, pending_mints, budget)
    orders += _entry_orders(state, batch, pending_mints, budget - len(orders))
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
