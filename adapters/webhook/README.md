# Generic webhook relay

`relay.py` polls Signalview and POSTs each verified, actionable call to any URL: TradersPost, 3Commas-style signal bots, a Zapier hook, or your own server. It needs only the standard library plus PyNaCl (already in this repo's `requirements.txt`) or `cryptography`.

## Run

```bash
python adapters/webhook/relay.py --url https://example.com/hook --markets BTC ETH SOL
python adapters/webhook/relay.py --url ... --once            # one pass, for cron
python adapters/webhook/relay.py --url ... --template payload.json --header "Authorization: Bearer XYZ"
```

## What it does

- Every `--every` seconds (default 300), it reads the current call for each market. Reads are cached for 3 minutes.
- It posts a call only if its signature checks out against the pinned key, it is for that market and style, its status is `actionable`, and it is still inside its one-bar window.
- Each call id is posted once (saved to `--state`). If a POST fails, it tries again on the next pass while the call is still actionable.
- If Signalview cannot be read, or a call is unsigned or altered, nothing is posted.

## Payload

The default is a flat JSON object:

```json
{"source": "signalview", "symbol": "BTC", "action": "long", "side": "buy", "entry": 87000.1,
 "stop_loss": 83500.0, "take_profit": 92000.0, "style": "swing", "call_id": "call_...",
 "issued_at_ms": 1798000000000, "valid_until_ms": 1798014400000}
```

(Example values, not a real call.) To match a receiver's format, pass `--template file.json`. In it, any string can contain the placeholders `{coin} {action} {side} {entry} {stop} {target} {style} {call_id} {confidence} {issued_at_ms} {valid_until_ms}`. A string that is exactly one placeholder keeps the value's type, so `"{stop}"` becomes a number. For example:

```json
{"ticker": "{coin}USD", "action": "{side}", "stopLoss": {"stopPrice": "{stop}"}, "takeProfit": {"limitPrice": "{target}"}}
```

Check the receiver's documented fields yourself; these templates are not tested against any particular service.

| Option | Default | Meaning |
|---|---|---|
| `--markets` | `BTC ETH SOL` | Hyperliquid coins (`xyz:TSLA` for HIP-3) |
| `--style` | `swing` | Signal stream (`swing` = 4h) |
| `--format` | `json` | `json` (template) or `octobot` (see `../octobot`) |
| `--header` | none | Extra request header, repeatable |
| `--pubkey` | pinned key | Signalview's signing key |
| `--state` | `webhook_sent.json` | Call ids already posted |

Requests identify themselves as `signalview-starter/<version> (webhook)`.

Past record only, not a forecast; paper-trade first.
