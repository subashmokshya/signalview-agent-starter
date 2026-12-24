# Freqtrade adapter

`SignalviewStrategy.py` is a Freqtrade `IStrategy` (interface version 3) that enters on Signalview's signed calls for Hyperliquid futures.

## Install

1. Copy `SignalviewStrategy.py` into `user_data/strategies/`.
2. Use Hyperliquid futures in your config (see Freqtrade's [Hyperliquid notes](https://www.freqtrade.io/en/stable/exchanges/#hyperliquid)):

```json
"trading_mode": "futures",
"margin_mode": "isolated",
"exchange": {"name": "hyperliquid", "pair_whitelist": ["BTC/USDC:USDC", "ETH/USDC:USDC", "SOL/USDC:USDC"]}
```

3. `freqtrade trade --strategy SignalviewStrategy --dry-run`

No extra packages: the signature check uses `cryptography`, which Freqtrade already installs (PyNaCl is used instead if present).

## What it does

- **Entry** (live and dry-run): every 5-minute candle, reads the current call for each pair (at most once per pair every 3 minutes). It sets `enter_long` or `enter_short` on the latest candle only if the call's signature checks out against the pinned key, its status is `actionable` (issued less than one 4h bar ago), and the price is still between its stop and target. `enter_tag` holds the call id.
- **Stop**: `custom_stoploss` places the call's stop price (`stoploss_from_absolute`). `stoploss = -0.20` is only a backstop.
- **Exit**: `custom_exit` closes at the call's target, or when Signalview replaces or resolves the call (a new call, or `flat`).
- If Signalview cannot be read, no new entries are made and open trades keep their stops.

## Options (class attributes)

| Attribute | Default | Meaning |
|---|---|---|
| `sv_style` | `swing` | Signal stream: `swing` = 4h calls. Others: `flash`, `scalp`, `position`, `macro` |
| `sv_pubkey` | pinned key | Signalview's signing key. If Signalview rotates it, the strategy stops entering until you update this |
| `sv_leverage` | `1.0` | Leverage per trade (capped by the exchange) |
| `sv_ledger_pages` | `5` | Backtest history to fetch, 200 calls per page |
| `timeframe` | `5m` | How often to look for a new call, not the call timeframe |

## Backtesting

The current call only describes now. In `backtesting` and `hyperopt` the strategy instead reads the signed history from `/v1/ledger` (default model, verified entry by entry) and marks each call on the candle in which it was issued, so Freqtrade enters at the next candle's open, still inside the call's window. There is no look-ahead. `mark_ledger()` is the helper if you want the column in your own strategy. The ledger only covers the period the live record exists for, so backtests are short.

Past record only, not a forecast; paper-trade first.
