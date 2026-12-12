# Pump.fun Paper Sprint

[![make.fun](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/walterhayes1918-lab/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/walterhayes1918-lab/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A deterministic paper-trading bot for the 6-hour pump.fun forward
replay (`agent-fun/replay/v2`, JSON lines on stdin/stdout), ranked by
net PnL with a prize bar above zero.

## Strategy: hunt the tail

Paid places in this arena sit at PnL levels only a runner reaches, so
capital preservation scores ~0 and loses. This bot instead buys many
young coins showing real crowd inflow (net inflow, distinct buyers,
buy/sell ratio, no single-buyer dominance, still rising recently),
sizes each ticket as large as the 1%-of-real-reserves order cap
allows up to 0.6 SOL, cuts losers at −32% or on rug-style outflow,
and lets winners run behind a wide 35% trailing stop with no fixed
take-profit. Most tickets are expected to die; one 5–20× pays for
them. Guardrails are respected: it keeps entering to clear the
20-coin round-trip bar (relaxing filters late if short) and brakes
sizing to stay inside the 50% drawdown limit.

## Run

The harness drives it: `hello`, then `batch` messages, one `reply`
per batch echoing `seq`. Standard library only, no network, malformed
input never crashes it, and identical input gives identical orders,
which the harness's two executions require byte for byte.
