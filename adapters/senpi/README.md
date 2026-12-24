# Senpi adapter

`signalview/` is a Senpi strategy package (Runtime 3.0 layout): `strategy.yaml`, `main/runtime.yaml`, and `main/scanners/scan.py` exporting `scan(inputs, ctx)`.

## Install

1. Copy `signalview/` to `strategies/signalview/` in your fork of `senpi-skills`.
2. Check it: `senpi validate strategies/signalview/main` and the repo's `validate_strategy.py`.
3. Simulate it, then deploy with `senpi-strategy-ops` (`deploy.py create signalview --budget <usd>`).

The scanner needs PyNaCl or `cryptography` in the runtime's Python for the signature check. Without either, every signature check fails and it emits nothing.

## What it does

Every 5 minutes, `scan(inputs, ctx)`:

1. reads the strategy's open positions (`strategy_get_clearinghouse_state`, read-only) and skips coins it already holds,
2. reads the current Signalview call for each coin in `universe` over HTTPS (cached 3 minutes, signature checked against a pinned key),
3. emits a signal only if the call is `actionable` and the price from `market_get_prices` is still between the call's stop and target.

Each signal has `asset`, `direction` (`LONG`/`SHORT`), `marginPct`, `leverage` (capped at `maxLeverage`), `signal_id` (the call id, so the runtime dedups it), `valid_for_seconds` (what is left of the call's one-bar window), and `data` with the call's entry, stop, target and confidence. Any read failure returns `[]`.

Exits use the DSL, which works in ROE percent, not prices, so it can only approximate the call: a hard stop at 9% ROE (about 4.5% price at 2x, near a typical swing stop), an R-ladder that locks gains as price moves toward the usual target, and a 5-day timeout. The scanner does not close a position when Signalview flips to `flat`.

## Inputs (`main/runtime.yaml`)

| Input | Default | Meaning |
|---|---|---|
| `universe` | `["BTC", "ETH", "SOL"]` | Coins to follow (HIP-3 coins as `xyz:NAME`) |
| `style` | `swing` | Signal stream (`swing` = 4h) |
| `marginPct` | `10` | Percent of withdrawable per position |
| `leverage` / `maxLeverage` | `2` / `3` | Leverage per signal and its cap |
| `pubkey` | pinned key | Optional: Signalview's signing key |

Past record only, not a forecast; paper-trade first.
