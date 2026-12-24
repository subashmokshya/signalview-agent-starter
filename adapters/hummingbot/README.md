# Hummingbot adapter

`signalview_v1.py` is a Hummingbot V2 directional controller (`DirectionalTradingControllerBase`) that turns Signalview's signed call into the controller's `signal` (+1 long, -1 short, 0 nothing).

## Install

1. Copy `signalview_v1.py` to `controllers/directional_trading/`.
2. In the Hummingbot client: `create --controller-config directional_trading.signalview_v1` (defaults: `hyperliquid_perpetual`, `BTC-USD`, leverage 1).
3. `create --script-config v2_with_controllers`, add the controller config, then `start --script v2_with_controllers.py --conf <that file>`.
4. Run it on `paper_trade` or with a small `total_amount_quote` first.

No extra packages: the signature check uses `cryptography`, which Hummingbot already installs.

## What it does

- `update_processed_data` reads the current call (off the event loop, cached 3 minutes) and sets `signal` only when the call is verified, `actionable`, not traded before, and the mid price is still between its stop and target.
- `get_executor_config` opens a `PositionExecutor` whose triple barrier uses the call's stop and target as fractions of the entry price, and a time limit of 30 signal bars (when Signalview closes an unresolved call).
- `stop_actions_proposal` stops the controller's active executors once Signalview replaces or resolves the call. If Signalview cannot be read, it does nothing and the barriers stay in charge.

## Options (controller config)

| Field | Default | Meaning |
|---|---|---|
| `sv_style` | `swing` | Signal stream (`swing` = 4h) |
| `sv_pubkey` | pinned key | Signalview's signing key; a rotated key stops entries until updated |
| `sv_time_limit` | `0` | Seconds before the executor closes; 0 = 30 signal bars |
| `leverage`, `total_amount_quote`, `max_executors_per_side` | 1, base default, 1 | Standard directional-controller fields |

Traded call ids are kept in memory, so after a restart a call that is still actionable could be entered again.

Past record only, not a forecast; paper-trade first.
