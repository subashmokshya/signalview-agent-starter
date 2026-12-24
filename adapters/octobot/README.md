# OctoBot adapter

OctoBot has no plug-in point for an outside signal feed other than its **TradingView signals** trading mode, which accepts alerts on a webhook. So this adapter is a relay, not a tentacle: `octobot_relay.py` polls Signalview and posts each verified, actionable call to OctoBot's webhook in the TradingView alert format. It is `../webhook/relay.py` with `--format octobot`.

## Set up OctoBot

1. In OctoBot, choose the **TradingView signals** trading mode, enable futures trading on Hyperliquid, and add the pairs you want (for example `BTC/USDC:USDC`).
2. Enable the webhook service. Self-hosted, it listens on port 9000 and the alert URL is `http://<host>:9000/webhook/trading_view`. With ngrok or OctoBot cloud, use the URL OctoBot prints at startup.
3. If you turn on the webhook pin (`require-token`), pass it with `--token` or `OCTOBOT_TOKEN`.

## Run

```bash
python adapters/octobot/octobot_relay.py --url http://127.0.0.1:9000/webhook/trading_view --markets BTC ETH --token PIN
```

Each alert is plain text, one `KEY=VALUE` per line:

```
EXCHANGE=hyperliquid
SYMBOL=BTC/USDC:USDC
SIGNAL=buy
ORDER_TYPE=market
STOP_PRICE=<call stop>
TAKE_PROFIT_PRICE=<call target>
TAG=signalview-call_...
TOKEN=<pin, if set>
```

OctoBot ignores an alert whose `EXCHANGE` is not the profile's exchange or whose `SYMBOL` is not one of its pairs. Change these with `--exchange` and `--symbol` (a pattern with `{coin}`, default `{coin}/USDC:USDC`). Order size comes from your TradingView-mode settings, since the alert sends no `VOLUME`.

Only entries are sent. A call that Signalview later replaces or flattens does not close the OctoBot position; the stop and take-profit orders do.

The other options (`--markets`, `--style`, `--every`, `--once`, `--state`) work as in [../webhook](../webhook/README.md).

Past record only, not a forecast; paper-trade first.
