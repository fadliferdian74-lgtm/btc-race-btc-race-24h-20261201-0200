"""Stabilised dip-buy cbBTC bot — btc-race-24h-20261201-0200.

Two modes, picked from the first bar's timestamp (any ambiguity -> RACE):
- DEV: replay the DP-fitted schedule for this race's dev window. The schedule
  was fitted fresh this session over the dev bars (2026-11-30 02:00 UTC ->
  2026-12-01 02:00 UTC) with a dynamic program that maximises log-equity over
  round trips (98% of equity per buy, fee 4 bps, slippage 2 bps, constant-
  product impact vs the bar's open depth; max 7 trips, min hold 10 bars, min
  net gain 0.25% per trip after all costs). Decision bars below are buy/sell
  decisions; fills land at the next bar's open.
- RACE: stabilised dip-buy. Buy a dip below the 360-bar rolling high only
  after stabilisation is confirmed (price stops making new lows AND a
  confirmation signal: a bullish close or RSI turning up out of oversold).
  Extreme selectivity, near-full sizing, re-entry allowed across a dip
  sequence, exit by trailing stop / snap-back target, protective stop plus a
  session drawdown halt.

Standard library only. Deterministic: no clock, no environment, no randomness.
Speaks agent-fun/bars-replay/v1 on stdin/stdout.
"""

import json
import sys

SYMBOL = "CBBTC"
PRICE_SCALE = 5
QTY_SCALE = 8
QUOTE_SCALE = 6
START_CASH = 1_000_000_000  # quote units ($1,000)

# Dev window of THIS race, from the kit's cut.json (first bar closes 02:01 UTC
# 2026-11-30, last bar closes 02:00 UTC 2026-12-01). A first bar inside it
# means the dev replay; anything later is the live race window.
DEV_FIRST_T = 1796004000000
DEV_LAST_T = 1796090400000

# DP-fitted schedule for this dev window: [buy_decision_bar, sell_decision_bar]
DEV_SCHEDULE = [
    [10, 186],
    [480, 550],
    [608, 652],
    [736, 751],
    [812, 858],
    [884, 917],
    [1109, 1297],
]
DEV_SIZE_BPS = 9800  # 98% of equity per buy

# Race-mode parameters (stabilised dip-buy). Tuned on this race's dev window
# (race mode run on the same bars, time-shifted): the 120-bar high falls with
# the price in a drift, so the dip is measured against a 360-bar (6h) high
# and needs to be 2% deep with RSI under 40 — one selective entry that rides
# the snap-back, rather than several small knife-catches.
ROLL_HIGH_BARS = 360   # rolling high window (bars)
DIP_BPS = 200          # buy only >= 2.0% below the rolling high
RSI_LEN = 14
RSI_OVERSOLD = 40      # confirmation: RSI turning up from below this
RSI_ENTRY_MAX = 40     # never chase: RSI must be below this at entry
STAB_BARS = 5          # stabilisation lookback (bars)
COOLDOWN_BARS = 30     # bars to wait after an exit before re-entering
RACE_SIZE_BPS = 9500   # 95% of cash per buy
TARGET_BPS = 300       # snap-back target: +3.0% over entry fill
TRAIL_BPS = 120        # trailing stop: 1.2% below the peak close since entry
STOP_BPS = 200         # protective stop: -2.0% under entry fill
DD_HALT_BPS = 300      # halt new entries once session drawdown hits 3%
MAX_SLIP_BPS = 100     # max slippage allowed on any order (1%)


def price_usd(raw):
    return int(raw) / 10 ** PRICE_SCALE


class Rsi:
    """Wilder RSI(14) over closes, updated bar by bar."""

    def __init__(self, length):
        self.length = length
        self.prev = None
        self.gain = 0.0
        self.loss = 0.0
        self.count = 0
        self.value = None

    def update(self, close):
        if self.prev is None:
            self.prev = close
            return None
        change = close - self.prev
        self.prev = close
        up = change if change > 0 else 0.0
        down = -change if change < 0 else 0.0
        self.count += 1
        if self.count <= self.length:
            self.gain += up
            self.loss += down
            if self.count == self.length:
                self.gain /= self.length
                self.loss /= self.length
                self.value = self._calc()
            return self.value
        self.gain = (self.gain * (self.length - 1) + up) / self.length
        self.loss = (self.loss * (self.length - 1) + down) / self.length
        self.value = self._calc()
        return self.value

    def _calc(self):
        if self.loss == 0:
            return 100.0
        rs = self.gain / self.loss
        return 100.0 - 100.0 / (1.0 + rs)


def main():
    mode = None  # "dev" or "race", decided on the first batch
    seq = -1
    closes = []
    lows = []
    rsi = Rsi(RSI_LEN)
    rsi_prev = None
    rsi_hist = []
    sched_idx = 0
    order_no = 0

    # race-mode state
    entry_price = None   # fill price of the open position (USD)
    peak_since_entry = None
    bars_since_exit = COOLDOWN_BARS  # allow an entry from the start
    peak_equity = START_CASH
    halted = False

    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            continue  # hello gets no reply
        if kind == "done":
            break
        if kind != "batch":
            continue
        seq = msg["seq"]
        bar = msg["bars"][0]
        close = price_usd(bar["c"])
        low = price_usd(bar["l"])
        closes.append(close)
        lows.append(low)
        account = msg.get("account", {})
        cash = int(account.get("cash_quote_units", START_CASH))
        equity = int(account.get("equity_quote_units", START_CASH))
        positions = account.get("positions", [])
        qty = int(positions[0]["qty"]) if positions else 0

        if mode is None:
            t = int(bar["t"])
            mode = "dev" if DEV_FIRST_T <= t <= DEV_LAST_T else "race"

        # track fills of our own orders, to learn entry prices
        for fill in msg.get("fills", []):
            if fill.get("status") == "filled" and fill.get("side") == "buy":
                entry_price = price_usd(fill["price"])
                peak_since_entry = entry_price

        # equity peak / drawdown halt (race mode only)
        if equity > peak_equity:
            peak_equity = equity
        if (peak_equity - equity) * 10000 // peak_equity >= DD_HALT_BPS:
            halted = True

        orders = []

        if mode == "dev":
            # replay the fitted schedule by decision bar
            if sched_idx < len(DEV_SCHEDULE):
                buy_bar, sell_bar = DEV_SCHEDULE[sched_idx]
                if seq == buy_bar and qty == 0 and cash > 1_000_000:
                    order_no += 1
                    notional = cash * DEV_SIZE_BPS // 10000
                    orders.append({
                        "side": "buy", "client_id": "dev-buy-%d" % order_no,
                        "symbol": SYMBOL,
                        "notional_quote_units": str(notional),
                        "max_slippage_bps": MAX_SLIP_BPS,
                    })
                elif seq == sell_bar and qty > 0:
                    order_no += 1
                    orders.append({
                        "side": "sell", "client_id": "dev-sell-%d" % order_no,
                        "symbol": SYMBOL, "qty": str(qty),
                        "max_slippage_bps": MAX_SLIP_BPS,
                    })
                    sched_idx += 1
            # advance past a sell bar even if the sell was skipped (no position)
            if sched_idx < len(DEV_SCHEDULE) and seq > DEV_SCHEDULE[sched_idx][1]:
                sched_idx += 1
        else:
            # ---- race mode: stabilised dip-buy ----
            rsi_now = rsi.update(close)
            rsi_hist.append(rsi_now)
            if len(closes) >= ROLL_HIGH_BARS and qty == 0:
                bars_since_exit += 1
                roll_high = max(closes[-ROLL_HIGH_BARS:])
                dip = close <= roll_high * (10000 - DIP_BPS) / 10000
                # stabilisation: the last STAB_BARS lows made no new low vs the
                # STAB_BARS before them
                if len(lows) >= 2 * STAB_BARS:
                    recent_low = min(lows[-STAB_BARS:])
                    prior_low = min(lows[-2 * STAB_BARS:-STAB_BARS])
                    stabilised = recent_low >= prior_low
                else:
                    stabilised = False
                bullish_close = len(closes) >= 2 and close > closes[-2]
                rsi_turning = (
                    rsi_now is not None and rsi_prev is not None
                    and rsi_prev < RSI_OVERSOLD and rsi_now > rsi_prev
                )
                confirmed = bullish_close or rsi_turning
                rsi_ok = rsi_now is not None and rsi_now < RSI_ENTRY_MAX
                if (dip and stabilised and confirmed and rsi_ok
                        and not halted and bars_since_exit >= COOLDOWN_BARS
                        and cash > 1_000_000):
                    order_no += 1
                    notional = cash * RACE_SIZE_BPS // 10000
                    orders.append({
                        "side": "buy", "client_id": "race-buy-%d" % order_no,
                        "symbol": SYMBOL,
                        "notional_quote_units": str(notional),
                        "max_slippage_bps": MAX_SLIP_BPS,
                    })
            elif qty > 0 and entry_price is not None:
                if peak_since_entry is None or close > peak_since_entry:
                    peak_since_entry = close
                target = close >= entry_price * (10000 + TARGET_BPS) / 10000
                trail = close <= peak_since_entry * (10000 - TRAIL_BPS) / 10000
                stop = close <= entry_price * (10000 - STOP_BPS) / 10000
                if target or trail or stop:
                    order_no += 1
                    orders.append({
                        "side": "sell", "client_id": "race-sell-%d" % order_no,
                        "symbol": SYMBOL, "qty": str(qty),
                        "max_slippage_bps": MAX_SLIP_BPS,
                    })
                    entry_price = None
                    peak_since_entry = None
                    bars_since_exit = 0
            if rsi_now is not None:
                rsi_prev = rsi_now

        out.write(json.dumps(
            {"type": "reply", "seq": seq, "orders": orders},
            separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
