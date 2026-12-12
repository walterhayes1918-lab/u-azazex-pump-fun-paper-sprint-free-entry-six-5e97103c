"""Pump.fun paper sprint bot: hunt the tail, pay for it with small cuts.

Deterministic, standard library only, speaks agent-fun/replay/v2 on
stdin/stdout: one JSON reply per batch, echoing the batch seq.

Why aggressive: this arena is ranked by net PnL with a prize bar of
PnL > 0, and earlier rounds showed the paid places sit at PnL levels
only a runner reaches. A capital-preservation bot structurally
cannot get there -- it scores ~0 and loses to anyone who caught one
coin. So this bot buys many young coins showing real crowd inflow,
sizes as large as the 1%-of-real-reserves order cap allows (capped
at 0.6 SOL), cuts losers fast, and lets winners run behind a wide
trailing stop instead of taking profit early. Most tickets are
expected to die; the design goal is that one 5-20x pays for all of
them. It also respects the arena guardrails: at least 20 coins
round-tripped (it keeps entering all window, relaxing entry filters
late if the count is short) and drawdown kept inside 50% (sizing
halves below 7 SOL equity, new buys stop below 5.6 SOL once the
20-coin bar is met).

Entry (all must hold):
- coin age <= 2500 slots, real reserves 6..70 SOL (deep enough that
  the 1% cap still allows a real ticket, not yet graduated);
- net inflow >= 2.5 SOL over the last 120 slots from >= 10 distinct
  buyers, buys outnumbering sells >= 3:1, no single buy over 55% of
  net inflow (a crowd, not one sniper), and inflow still positive
  over the last 40 slots (not already rolling over).

Exits: stop -32%, rug exit on heavy net outflow while held, trail
35% below peak once up >= 40% (wide: runners are volatile), time
stop 7000 slots. No fixed take-profit.

Robustness: every line is parsed defensively; malformed input is
skipped, a batch always gets a reply, and no exception escapes.
"""

import collections
import json
import sys

LAMPORTS = 1_000_000_000
FEE_KEEP = 0.9875  # after ~125 bps protocol+creator fees

WINDOW = 120          # slots of flow history per coin
RECENT = 40
MAX_AGE = 2500
MIN_REAL = 6.0
MAX_REAL = 70.0
MIN_NET = 2.5
MIN_BUYERS = 10
MIN_RATIO = 3.0
MAX_BIG_SHARE = 0.55
MAX_TICKET = 0.6      # SOL
MIN_TICKET = 0.05
MAX_BUYS = 70
STOP = 0.32
TRAIL = 0.35
TRAIL_ARM = 0.40
MAX_HOLD = 7000
RUG_OUTFLOW = -2.0    # net SOL over RECENT slots while held
SLIPPAGE_BPS = 1000  # wide: a refused fill still pays the tx fee


class Coin:
    __slots__ = ("born", "vq", "vt", "real", "flow", "done")

    def __init__(self, slot):
        self.born = slot
        self.vq = 0.0
        self.vt = 0
        self.real = 0.0
        self.flow = collections.deque()  # (slot, signed_sol, user, is_buy)
        self.done = False


class Bot:
    def __init__(self, hello):
        self.cash = int(hello.get("capital", {}).get("lamports", 0))
        caps = hello.get("caps", {}) or {}
        self.max_pos = int(caps.get("max_open_positions", 5))
        self.max_order_bps = int(caps.get("max_order_bps_of_real_reserve", 100))
        self.max_orders = int(caps.get("max_orders_per_batch", 16))
        self.coins = {}
        self.positions = {}   # mint -> (tokens, cost_lamports)
        self.pending = {}     # client_id -> order
        self.entry_slot = {}
        self.peak = {}        # mint -> best exit value, SOL
        self.bought = set()   # distinct coins ever bought
        self.buys_sent = 0
        self.counter = 0
        self.start_slot = None

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = self.coins[mint] = Coin(slot)
        return c

    def absorb(self, batch):
        for fill in batch.get("fills", []) or []:
            if isinstance(fill, dict):
                self.pending.pop(fill.get("client_id"), None)
        account = batch.get("account", {}) or {}
        if "cash_lamports" in account:
            self.cash = int(account["cash_lamports"])
        self.positions = {}
        for p in account.get("positions", []) or []:
            tokens = int(p["token_amount"])
            if tokens > 0:
                self.positions[p["mint"]] = (tokens, int(p["cost_lamports"]))
        for mark in batch.get("marks", []) or []:
            c = self.coin(mark["mint"], int(mark["slot"]))
            c.vq = int(mark["virtual_quote_reserves"]) / LAMPORTS
            c.vt = int(mark["virtual_token_reserves"])
            c.real = int(mark["real_quote_reserves"]) / LAMPORTS
        for event in batch.get("events", []) or []:
            kind = event.get("event")
            slot = int(event["slot"])
            c = self.coin(event["mint"], slot)
            if kind == "CreateEvent":
                c.born = slot
                c.vq = int(event["virtual_quote_reserves"]) / LAMPORTS
                c.vt = int(event["virtual_token_reserves"])
                c.real = 0.0
            elif kind == "TradeEvent":
                c.vq = int(event["virtual_quote_reserves"]) / LAMPORTS
                c.vt = int(event["virtual_token_reserves"])
                c.real = int(event["real_quote_reserves"]) / LAMPORTS
                sol = int(event["sol_amount"]) / LAMPORTS
                is_buy = event.get("is_buy") in (True, "True", "true", 1)
                c.flow.append((slot, sol if is_buy else -sol,
                               str(event.get("user", "")), is_buy))
                while c.flow and c.flow[0][0] < slot - WINDOW:
                    c.flow.popleft()
            else:
                c.done = True

    def exit_value(self, mint):
        tokens, _ = self.positions[mint]
        c = self.coins.get(mint)
        if c is None or c.vq <= 0 or c.vt <= 0:
            return None
        return c.vq * tokens / (c.vt + tokens) * FEE_KEEP

    def equity_sol(self):
        total = self.cash / LAMPORTS
        for mint in self.positions:
            v = self.exit_value(mint)
            if v:
                total += v
        return total

    def order(self, side, mint, amount):
        self.counter += 1
        o = {"side": side, "client_id": "o%d" % self.counter, "mint": mint,
             "max_slippage_bps": SLIPPAGE_BPS}
        o["quote_lamports" if side == "buy" else "token_amount"] = \
            str(int(amount))
        return o

    def decide(self, slot):
        if self.start_slot is None:
            self.start_slot = slot
        orders = []
        pending_mints = {o["mint"] for o in self.pending.values()}

        # --- exits: cut fast, let runners run
        for mint in sorted(self.positions):
            if mint in pending_mints:
                continue
            tokens, cost = self.positions[mint]
            value = self.exit_value(mint)
            if value is None:
                continue
            cost_sol = cost / LAMPORTS
            peak = max(self.peak.get(mint, value), value)
            self.peak[mint] = peak
            held = slot - self.entry_slot.get(mint, slot)
            c = self.coins.get(mint)
            recent_net = sum(f[1] for f in c.flow
                             if f[0] >= slot - RECENT) if c else 0.0
            sell = (
                value <= cost_sol * (1 - STOP)
                or held > MAX_HOLD
                or (peak >= cost_sol * (1 + TRAIL_ARM)
                    and value < peak * (1 - TRAIL))
                or (recent_net <= RUG_OUTFLOW
                    and value < cost_sol * 1.2)
            )
            if sell:
                orders.append(self.order("sell", mint, tokens))

        # --- entries: crowd inflow on young coins, sized to the cap
        committed = len(set(self.positions) | pending_mints)
        equity = self.equity_sol()
        # Late-window quota pressure: the 20-coin bar outranks filters.
        elapsed = slot - self.start_slot
        quota_short = len(self.bought) < 24
        relax = 0.55 if (quota_short and elapsed > 30000) else 1.0
        dd_brake = equity < 5.6 and not quota_short
        if (self.buys_sent < MAX_BUYS and committed < self.max_pos
                and not dd_brake):
            cands = []
            for mint, c in self.coins.items():
                if mint in self.positions or mint in pending_mints or c.done:
                    continue
                if slot - c.born > MAX_AGE:
                    continue
                if not MIN_REAL * relax <= c.real <= MAX_REAL:
                    continue
                net = sum(f[1] for f in c.flow)
                if net < MIN_NET * relax:
                    continue
                buys = [f for f in c.flow if f[3]]
                sells = len(c.flow) - len(buys)
                if sells and len(buys) / sells < MIN_RATIO * relax:
                    continue
                if len({f[2] for f in buys}) < MIN_BUYERS * relax:
                    continue
                if buys and max(f[1] for f in buys) > MAX_BIG_SHARE * net:
                    continue
                recent = sum(f[1] for f in c.flow if f[0] >= slot - RECENT)
                if recent <= 0:
                    continue
                cands.append((net + recent, mint))
            cands.sort(key=lambda x: (-x[0], x[1]))
            size_scale = 0.5 if equity < 7.0 else 1.0
            for _score, mint in cands:
                if self.buys_sent >= MAX_BUYS or committed >= self.max_pos:
                    break
                c = self.coins[mint]
                cap_sol = c.real * self.max_order_bps / 10000.0 * 0.95
                size = min(MAX_TICKET * size_scale, cap_sol,
                           self.cash / LAMPORTS * 0.25)
                if size < MIN_TICKET:
                    continue
                orders.append(self.order("buy", mint, size * LAMPORTS))
                self.entry_slot[mint] = slot
                self.bought.add(mint)
                self.buys_sent += 1
                committed += 1

        orders = orders[: self.max_orders]
        for o in orders:
            self.pending[o["client_id"]] = o
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        try:
            if kind == "hello":
                bot = Bot(msg)
            elif kind == "batch" and bot is not None:
                bot.absorb(msg)
                orders = bot.decide(int(msg.get("slot", 0)))
                out.write(json.dumps(
                    {"type": "reply", "seq": msg.get("seq"),
                     "orders": orders}, separators=(",", ":")) + "\n")
                out.flush()
            elif kind == "done":
                return
        except Exception:
            # A batch must always get a reply; never crash the run.
            if kind == "batch":
                try:
                    out.write(json.dumps(
                        {"type": "reply", "seq": msg.get("seq"),
                         "orders": []}, separators=(",", ":")) + "\n")
                    out.flush()
                except Exception:
                    return


if __name__ == "__main__":
    main()
