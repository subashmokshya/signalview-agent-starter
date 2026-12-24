# signalview-agent-starter

A small Hyperliquid trading agent you can read in five minutes. It follows [Signalview](https://www.signalview.xyz)'s signed trading calls, checks each signature itself, and trades a **paper account by default**. No API key, no sign-up, no wallet needed to try it.

```bash
git clone https://github.com/subashmokshya/signalview-agent-starter
cd signalview-agent-starter
pip install -r requirements.txt
python agent.py
```

```
19:42:07 paper short SOL $500 at 89.21
19:47:08 nothing to do
21:12:10 paper close SOL at 87.80 (target) pnl $+7.45
```

(Sample output to show the format, not a result.)

## What it does

Every five minutes, for each market on its watch list, the agent:

1. reads the latest call (`long`, `short` or `flat`, with a stop and a target),
2. closes its position if that call has ended or been replaced,
3. opens a position only when the call is still **actionable** (issued less than one signal bar ago), its ed25519 signature checks out, and the price has not already passed the stop or the target.

The whole loop is `step()` in [`agent.py`](agent.py), about 20 lines. Change it to make the agent yours: add your own filter, size by confidence, ask an LLM for a second opinion, or trade a different list.

| File | What is in it |
|---|---|
| `agent.py` | The loop and the command line |
| `signalview.py` | Read a call, the feed and the track record; verify a signature |
| `brokers.py` | `PaperBroker` (a local pretend account) and `HyperliquidBroker` (real orders) |
| `adapters/` | Drop-in versions for other bot frameworks (below) |
| `tests/` | Tests that run without the network |

## Options

```bash
python agent.py --markets BTC HYPE --style scalp --usd 250
python agent.py --once          # one pass, then exit (for cron)
```

| Style | Signal bar |
|---|---|
| `flash` | 15 minutes |
| `scalp` | 1 hour |
| `swing` (default) | 4 hours |
| `position` | 1 day |
| `macro` | 3 days |

The paper account starts with $10,000 and is kept in `paper_book.json`. It fills at Hyperliquid's mid price and charges the 0.045% taker fee per side. It does not model funding or slippage, so real results would be somewhat worse.

## Check the record before you trust it

The calls are a published record, not a promise. Every call is signed and chained to the one before it when it is issued, so past calls cannot be edited or removed, and each is later resolved against real candles. Look at the numbers yourself:

```python
import signalview
print(signalview.track_record("BTC", "swing"))
```

Returns in the record are unlevered price moves before fees and funding. Some markets and styles have a negative record. Nothing here is financial advice.

To pin the signing key instead of trusting the one the API sends with each call, pass it with `--pubkey`. The key in use when this was written:

```
454dea91146d0f41a679b5f070ee1fe6d1b8c28eab72529d579d12460f5099de
```

The current one is always at `https://www.signalview.xyz/api/signals?op=agent_pubkey`.

## Live trading

**Run the paper account for a while first.** Perpetual futures use leverage and you can lose your whole balance.

```bash
pip install hyperliquid-python-sdk
export HL_PRIVATE_KEY=0x...   # an API wallet key: it can trade but cannot withdraw
export HL_ACCOUNT=0x...       # the address of the account that holds the funds
python agent.py --live --usd 20
```

- Create an API wallet at app.hyperliquid.xyz/API and use its key, not your main key. The agent never sends your key anywhere; it signs orders on your machine.
- Every position is placed with a stop-loss and a take-profit order resting on the exchange.
- The agent leaves alone any market where you already hold a position it did not open.
- It trades Hyperliquid's main market list. Stock and index markets (`xyz:TSLA` and similar) work in paper mode only.
- Leverage is set to 3x per market. Change `max_leverage` in `brokers.py`.

**How far the live path has been tested:** the rounding and order logic follow what Signalview runs in production, and this code was run against Hyperliquid mainnet with an unfunded throwaway key, which gets as far as Hyperliquid's account check. It has not yet been run with real funds from this repository. Start with the smallest size.

**Builder fee.** Live orders carry Signalview's builder code, which adds 0.1% per fill on top of Hyperliquid's fee and is how this project is funded. It only applies after you approve the builder address `0x7c7f5Fab1e78a08274a2f2a36C4E7dD3557C9cfa` in your Hyperliquid account; without approval the order is placed with no builder fee. To switch it off, use `HyperliquidBroker(builder=False)`.

## Adapters for other bot frameworks

Already running a bot? Each adapter is one file (or folder) that reads the same signed calls, refuses any call whose signature does not check out, acts only on `actionable` calls, reads each market at most once every 3 minutes, and does nothing if Signalview cannot be reached. All default to the `swing` (4h) stream. Check its live record first (`signalview.track_record(style="swing")`, losses included) and decide for yourself.

| Framework | Folder | What it is |
|---|---|---|
| [Freqtrade](https://github.com/freqtrade/freqtrade) | [`adapters/freqtrade`](adapters/freqtrade) | `IStrategy` with the call's stop and target; backtests replay the signed ledger |
| [Jesse](https://github.com/jesse-ai/jesse) | [`adapters/jesse`](adapters/jesse) | `Strategy` with `should_long/should_short`, stop and target from the call |
| [Hummingbot](https://github.com/hummingbot/hummingbot) | [`adapters/hummingbot`](adapters/hummingbot) | V2 directional controller; the call becomes the signal and the triple barrier |
| [Senpi](https://github.com/Senpi-ai/senpi-skills) | [`adapters/senpi`](adapters/senpi) | Strategy package with `scan(inputs, ctx)` |
| [OctoBot](https://github.com/Drakkar-Software/OctoBot) | [`adapters/octobot`](adapters/octobot) | Relay to OctoBot's TradingView-signals webhook |
| Any webhook | [`adapters/webhook`](adapters/webhook) | POSTs verified calls as JSON in a shape you choose (TradersPost, 3Commas-style receivers) |

Past record only, not a forecast; paper-trade first. Each adapter carries its own copy of the verify code so it works as a single file; `python adapters/sync_vendor.py` keeps the copies identical.

Requests identify themselves as signalview-starter so we can count usage; no personal data is sent.

## Use it from an LLM agent instead

The same data is available as an MCP server with no install:

```bash
claude mcp add --transport http signalview https://www.signalview.xyz/mcp
```

See [signalview-mcp](https://github.com/subashmokshya/signalview-mcp) and the [agent API docs](https://www.signalview.xyz/agent-api.md). A walk-through of this bot is at [Python Hyperliquid Trading Bot That Follows Signed Signals](https://www.signalview.xyz/blog/python-hyperliquid-signal-bot), and the plain REST API (no key) is described in [Hyperliquid Trading Signals API](https://www.signalview.xyz/blog/hyperliquid-trading-signals-api).

## Tests

```bash
python -m pytest -q        # or: python -m unittest discover tests
```

The adapter tests stub each framework, so none needs to be installed.

## License

MIT
