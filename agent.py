"""A Hyperliquid trading agent that follows Signalview's signed calls.

    python agent.py                      # paper account, BTC ETH SOL, 4h calls
    python agent.py --style scalp --markets BTC HYPE --usd 250
    python agent.py --live               # real orders; read the README first
"""
import argparse
import time

import signalview
from brokers import HyperliquidBroker, PaperBroker

signalview.CLIENT = "agent"


def step(broker, markets, style, usd, pubkey=None):
    """One pass over the watch list. Returns what it did, as lines of text."""
    log = list(broker.tick())
    for coin in markets:
        entry = signalview.get_call(coin, style)
        if entry is None:
            continue
        held = broker.position(coin)
        if held and held.get("foreign"):
            continue  # a position the agent did not open: leave that market alone
        if held and (held["call_id"] != entry["id"] or entry["status"] == "resolved"):
            log.append(broker.close(coin, "call ended"))
            held = None
        call = entry["call"]
        fresh = entry["status"] == "actionable" and not broker.traded(entry["id"])
        if not held and fresh and call["action"] in ("long", "short"):
            signalview.verify(entry, pubkey)  # raises if the call is not Signalview's
            lo, hi = sorted((call["stop_loss"], call["take_profit"]))
            if not lo < broker.price(coin) < hi:
                continue  # the market already ran past the stop or the target
            log.append(broker.open(coin, {**call, "id": entry["id"]}, usd))
    return log


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--markets", nargs="+", default=["BTC", "ETH", "SOL"])
    p.add_argument("--style", default="swing", choices=list(signalview.STYLES))
    p.add_argument("--usd", type=float, default=500, help="size of each position in dollars")
    p.add_argument("--every", type=int, default=300, help="seconds between passes")
    p.add_argument("--once", action="store_true", help="run one pass and exit")
    p.add_argument("--live", action="store_true", help="place real orders on Hyperliquid")
    p.add_argument("--pubkey", help="Signalview signing key you pinned; default trusts the API's")
    a = p.parse_args()
    broker = HyperliquidBroker() if a.live else PaperBroker()
    while True:
        try:
            for line in step(broker, a.markets, a.style, a.usd, a.pubkey) or ["nothing to do"]:
                print(time.strftime("%H:%M:%S"), line, flush=True)
        except Exception as e:  # a network error should not stop the agent
            print(time.strftime("%H:%M:%S"), "error:", e, flush=True)
        if a.once:
            break
        time.sleep(a.every)
