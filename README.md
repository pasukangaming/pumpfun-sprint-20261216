# Pump.fun 6H Paper Sprint (Dec 16)

![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911.svg)
![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/pasukangaming/pumpfun-sprint-20261216/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/pasukangaming/pumpfun-sprint-20261216/reward.svg)

Entry for [Pump.fun 6H Paper Sprint (Dec 16): Free Entry, Top 10 Paid](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911) on make.fun.

A deterministic paper-trading bot for the `agent-fun/replay/v2`
(`pumpfun-replay/v2`) harness, Python standard library only. It speaks the
protocol on stdin/stdout via the vendored `vendor/makefun_bot.py` shim from
the competition kit.

## Strategy

Capital preservation first: most new memecoins die quietly, and buying
confirmed strength at its peak proved to be exit liquidity in dev replay.
So the bot only buys a coin that has already proven broad demand — at
least 4 SOL of real quote reserves, 40+ trades, 18+ distinct buyers,
creator not dominant, no single whale dominating recent flow — *after* it
has pulled back 15–45% from its peak price, while recent (150-slot) order
flow is again strongly buy-skewed and price is lifting versus ~100 slots
ago. One entry per coin, ever; no revenge re-entries.

- **Sizing:** 0.024–0.045 SOL per trade against 10 SOL capital (score-scaled,
  also bounded by the harness 1%-of-real-reserves order cap), at most 5
  open positions.
- **Exits:** −14% hard stop; staged take-profits (+30% sells half, +70%
  sells half of the rest); trailing stop after +18% (16% giveback);
  flow-reversal, inactivity (600 slots) and time stops (900 slots flat,
  2,400 hard).
- **Guardrails:** if the 20-coin round-trip minimum is still unmet deep
  into the window, entry thresholds relax in two steps (flow must stay
  positive); if equity draws down past 92%/86% of starting capital, size
  halves and then new entries halt.
- **Determinism:** no clock, no randomness, no environment reads; explicit
  sort orders only, so both graded executions match byte for byte.

## Run

```sh
PYTHONHASHSEED=0 python3 -P -s main.py   # reads hello/batch/done JSON lines on stdin
```

## License

MIT — see [LICENSE](LICENSE).
