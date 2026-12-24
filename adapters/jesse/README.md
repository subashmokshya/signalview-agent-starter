# Jesse adapter

`Signalview/__init__.py` is a Jesse `Strategy` that trades Signalview's signed calls with the call's own stop and target.

## Install

1. Copy the `Signalview/` folder into your Jesse project's `strategies/` folder.
2. Add a route with strategy `Signalview`, for example exchange `Hyperliquid Perpetual`, symbol `BTC-USDC`, timeframe `5m` (how often it looks; the calls themselves are 4h).
3. Paper-trade it first.

No extra packages: the signature check uses `cryptography`, which Jesse already installs.

## What it does

- `should_long` / `should_short`: true when the current call is verified, `actionable`, in that direction, not taken before, and the price is still between its stop and target.
- `go_long` / `go_short`: market entry of `sv_fraction` of the balance, with `self.stop_loss` and `self.take_profit` set to the call's stop and target.
- `update_position`: closes the position when Signalview replaces or resolves the call.
- Network error or a bad signature: no entry. Reads are cached for 3 minutes per symbol.
- Backtests: reads the signed history from `/v1/ledger` once per route and replays it by `self.time`. History only covers the live record, so it is short.

## Options (class attributes)

| Attribute | Default | Meaning |
|---|---|---|
| `sv_style` | `swing` | Signal stream (`swing` = 4h) |
| `sv_fraction` | `0.10` | Share of the balance per position |
| `sv_pubkey` | pinned key | Signalview's signing key; a rotated key stops entries until updated |
| `sv_ledger_pages` | `5` | Backtest history, 200 calls per page |

Past record only, not a forecast; paper-trade first.
