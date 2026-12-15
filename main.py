"""Flow-rider: a deterministic pump.fun paper-trading bot for the 6h replay sprint.

Idea in one line: most fresh coins die quietly, a few catch real buy flow in
their first minutes, so ride only coins whose reserves and price are already
climbing together, clip small, and get out fast on profit, loss, or time.

Rules the strategy lives by:
  * 10 SOL paper capital, at most 5 open positions, clips of 0.05 to 0.15 SOL.
  * Entry needs traction plus momentum: real quote reserves of at least 1 SOL,
    several trades seen, and both price and reserves up over a recent lookback
    window. Coins that already went vertical are skipped, buying the top of a
    pump is how paper accounts go to zero.
  * Every mint is bought at most once. That keeps the round-trip count spread
    across distinct coins (the guardrail wants 20 or more) and stops the bot
    from paying fees churning the same ticker.
  * Exits are mechanical: take profit, stop loss, a hard time exit, or an
    early exit when reserves collapse under a losing position.
  * If no clean setup shows up for a long stretch, entry standards relax in
    two steps so the bot still completes enough round trips before the window
    closes. Relaxed clips are smaller, because a forced trade deserves less
    size than a chosen one.
  * Fully deterministic: no clock, no randomness, no network. Decisions come
    only from curve reserves and trade counts the harness reports, and ties
    are broken by mint address so both grading runs agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# Clip sizes. Strong momentum earns the top clip, a pacing-forced entry the
# smallest. All comfortably above the 0.01 SOL round-trip guardrail minimum.
CLIP_STRONG = 15 * SOL // 100
CLIP_BASE = 10 * SOL // 100
CLIP_RELAXED = 5 * SOL // 100
MIN_CLIP = 3 * SOL // 100  # below this the size cap makes the trade pointless

# Entry shape: fresh, already funded by real buyers, not yet near completion.
MIN_RESERVE = 1 * SOL
MAX_RESERVE = 60 * SOL
MIN_TRADES = 5
MAX_AGE_SLOTS = 2500
LOOKBACK_SLOTS = 120
MIN_PRICE_GROWTH = 0.04
MIN_RESERVE_GROWTH = 0.04
MAX_PRICE_GROWTH = 1.50  # more than this over the lookback means we are late

# Exit shape. A plain take profit caps the rare runner that pays for many
# small losses, so once a position is well up a trailing stop takes over:
# let it run, but hand back at most a quarter of the peak gain.
TAKE_PROFIT = 1.35
STOP_LOSS = 0.75
TRAIL_ARM = 1.60       # trailing stop arms once the position is up 60%
TRAIL_GIVEBACK = 0.75  # exit if value falls to 75% of its peak ratio
MAX_HOLD_SLOTS = 900
RESERVE_COLLAPSE = 0.60  # reserves fell to 60% of their peak while we hold

# Pacing: relax standards when too long passes without a buy, so the run still
# banks its 20-plus distinct round trips inside the 6 hour window.
RELAX_AFTER_SLOTS = 1500
FORCE_AFTER_SLOTS = 3500
TARGET_ROUND_TRIPS = 28

BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 2000
MAX_BUYS_PER_BATCH = 2

# Bot memory. Dicts keep insertion order, which keeps iteration deterministic.
snapshots = {}       # mint -> list of (slot, real_quote_reserves, price)
bought = set()       # every mint ever bought (membership tests only)
buy_slot = {}        # mint -> slot the buy was sent
peak_reserve = {}    # mint -> highest real quote reserves seen while held
peak_ratio = {}      # mint -> highest value-to-cost ratio seen while held
selling = set()      # mints with a sell already sent and not yet gone
round_trips = 0      # sells sent for mints we bought
first_slot = None
last_buy_slot = None


def price_of(curve):
    """Spot price in lamports per raw token unit, as a float for ratios."""
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def remember(state):
    """Snapshot every live curve so momentum can be measured over a lookback."""
    slot = state.slot
    for mint, curve in state.curves.items():
        if curve.complete or curve.real_quote_reserves <= 0:
            continue
        hist = snapshots.get(mint)
        if hist is None:
            hist = snapshots[mint] = []
        if hist and hist[-1][0] == slot:
            continue
        if hist and hist[-1][1] == curve.real_quote_reserves:
            continue
        hist.append((slot, curve.real_quote_reserves, price_of(curve)))
        # Keep roughly the last 600 slots; older points cannot be a lookback.
        while len(hist) > 2 and hist[0][0] < slot - 600:
            hist.pop(0)
        if len(hist) > 80:
            del hist[: len(hist) - 80]
    # Forget stale history for coins we neither hold nor could still buy.
    if len(snapshots) > 4000:
        for mint in list(snapshots):
            curve = state.curves.get(mint)
            if mint not in state.positions and (curve is None or curve.complete):
                del snapshots[mint]


def growth_over_lookback(mint, slot):
    """(price growth, reserve growth) versus the snapshot nearest the lookback."""
    hist = snapshots.get(mint)
    if not hist or len(hist) < 2:
        return None
    target = slot - LOOKBACK_SLOTS
    base = None
    for point in hist:
        if point[0] <= target:
            base = point
        else:
            break
    if base is None:
        base = hist[0]
    now = hist[-1]
    if now[0] - base[0] < 20 or base[1] <= 0 or base[2] <= 0:
        return None
    return now[2] / base[2] - 1.0, now[1] / base[1] - 1.0


def exit_orders(state, budget):
    """Mechanical exits for held positions, oldest buys first."""
    global round_trips
    orders = []
    held = sorted(state.positions.items(), key=lambda item: (buy_slot.get(item[0], 0), item[0]))
    for mint, holding in held:
        if len(orders) >= budget:
            break
        if mint in selling:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue  # the harness closes completed curves itself
        peak = peak_reserve.get(mint, 0)
        if curve.real_quote_reserves > peak:
            peak_reserve[mint] = peak = curve.real_quote_reserves
        entry_price = holding.cost_lamports / holding.token_amount if holding.token_amount else 0.0
        ratio = price_of(curve) / entry_price if entry_price > 0 else 1.0
        held_slots = state.slot - buy_slot.get(mint, state.slot)
        best = peak_ratio.get(mint, ratio)
        if ratio > best:
            peak_ratio[mint] = best = ratio
        collapsed = peak > 0 and curve.real_quote_reserves <= peak * RESERVE_COLLAPSE and ratio < 1.0
        trailed_out = best >= TRAIL_ARM and ratio <= best * TRAIL_GIVEBACK
        # Between TAKE_PROFIT and TRAIL_ARM the plain take profit still fires;
        # past TRAIL_ARM only the trailing stop (or time) ends the trade.
        banked = best < TRAIL_ARM and TAKE_PROFIT <= ratio
        if banked or trailed_out or ratio <= STOP_LOSS or held_slots >= MAX_HOLD_SLOTS or collapsed:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
            selling.add(mint)
            round_trips += 1
    return orders


def candidate_score(state, mint, curve, mode):
    """Score a possible entry, or None when the coin does not qualify.

    mode 0 is the strict momentum setup, mode 1 the relaxed pacing setup and
    mode 2 the forced setup used only after a very long dry spell.
    """
    if mint in bought or mint in state.positions or curve.complete:
        return None
    reserve = curve.real_quote_reserves
    if reserve > MAX_RESERVE:
        return None
    if curve.created_slot is not None and state.slot - curve.created_slot > MAX_AGE_SLOTS * (1 + mode):
        return None
    growth = growth_over_lookback(mint, state.slot)
    if mode == 0:
        if reserve < MIN_RESERVE or curve.trades < MIN_TRADES or growth is None:
            return None
        price_growth, reserve_growth = growth
        if price_growth < MIN_PRICE_GROWTH or price_growth > MAX_PRICE_GROWTH:
            return None
        if reserve_growth < MIN_RESERVE_GROWTH:
            return None
        # Reward joint price and reserve momentum, with a small bonus for a
        # deeper reserve that can absorb our exit.
        return price_growth + reserve_growth + min(reserve / SOL, 20.0) / 100.0
    if mode == 1:
        if reserve < 4 * SOL // 10 or curve.trades < 3:
            return None
        if growth is not None and growth[0] < -0.05:
            return None  # still falling, pacing is no excuse to catch a knife
        return reserve / SOL + (growth[0] if growth else 0.0)
    if reserve < SOL // 4 or curve.trades < 2:
        return None
    if growth is not None and growth[0] < -0.15:
        return None
    return reserve / SOL


def entry_orders(state, budget, slots_free, free_cash):
    """Buy the best qualifying fresh coins, at most a couple per batch."""
    global last_buy_slot
    if budget <= 0 or slots_free <= 0:
        return []
    dry = state.slot - (last_buy_slot if last_buy_slot is not None else first_slot)
    need_trips = round_trips + len(state.positions) < TARGET_ROUND_TRIPS
    if need_trips and dry >= FORCE_AFTER_SLOTS:
        mode = 2
    elif need_trips and dry >= RELAX_AFTER_SLOTS:
        mode = 1
    else:
        mode = 0
    scored = []
    for mint, curve in state.curves.items():
        score = candidate_score(state, mint, curve, mode)
        if score is not None:
            scored.append((-score, mint))
    scored.sort()
    tx = state.tx_fee_lamports()
    orders = []
    for _neg_score, mint in scored:
        if len(orders) >= min(budget, MAX_BUYS_PER_BATCH, slots_free):
            break
        cap = state.max_buy_lamports(mint)
        if cap < MIN_CLIP:
            continue
        curve = state.curves[mint]
        growth = growth_over_lookback(mint, state.slot)
        strong = mode == 0 and growth is not None and growth[0] >= 0.20 and curve.real_quote_reserves >= 3 * SOL
        clip = CLIP_STRONG if strong else CLIP_BASE if mode == 0 else CLIP_RELAXED
        amount = min(clip, cap)
        if free_cash < amount + tx:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount, "max_slippage_bps": BUY_SLIPPAGE_BPS}
        )
        bought.add(mint)
        buy_slot[mint] = state.slot
        peak_reserve[mint] = curve.real_quote_reserves
        free_cash -= amount + tx
        last_buy_slot = state.slot
    return orders


def on_batch(state, batch):
    global first_slot, last_buy_slot
    if first_slot is None:
        first_slot = state.slot
        last_buy_slot = state.slot
    remember(state)
    # Positions that disappeared have finished selling; let the mint go.
    for mint in list(selling):
        if mint not in state.positions:
            selling.discard(mint)
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, budget)
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # A sell sent this batch still occupies its slot until it fills, so new
    # buys only use slots that are genuinely free right now.
    orders.extend(entry_orders(state, budget - len(orders), slots_free, state.free_cash_lamports()))
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
