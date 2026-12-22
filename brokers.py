"""Where the agent sends its trades.

PaperBroker keeps a pretend account in a local file and needs nothing.
HyperliquidBroker places real orders with your own key (see README first).
Both expose: price(coin), position(coin), traded(call_id), open(coin, call, usd),
close(coin, why), tick().
"""
import json
import math
import os
import time

import requests

HL_INFO = "https://api.hyperliquid.xyz/info"
FEE = 0.00045  # Hyperliquid taker fee per side, used by the paper account
# Signalview's builder address. A filled order pays it 0.1% on top of
# Hyperliquid's fee, only after you approve it (README, "Live trading").
BUILDER = {"b": "0x7c7f5fab1e78a08274a2f2a36c4e7dd3557c9cfa", "f": 100}


def mids(dex=""):
    body = {"type": "allMids"}
    if dex:
        body["dex"] = dex
    r = requests.post(HL_INFO, json=body, timeout=15)
    r.raise_for_status()
    return {k: float(v) for k, v in r.json().items()}


def mid(coin):
    dex = coin.split(":")[0] if ":" in coin else ""
    return mids(dex)[coin]


class PaperBroker:
    """Pretend account. Fills at Hyperliquid's mid price and charges the taker fee.

    Funding and slippage are not modelled, so real results will be a little worse.
    """

    def __init__(self, path="paper_book.json", cash=10_000.0):
        self.path = path
        self.book = {"cash": cash, "positions": {}, "closed": []}
        if os.path.exists(path):
            with open(path) as f:
                self.book = json.load(f)

    def _save(self):
        with open(self.path, "w") as f:
            json.dump(self.book, f, indent=1)

    def price(self, coin):
        return mid(coin)

    def position(self, coin):
        return self.book["positions"].get(coin)

    def traded(self, call_id):
        """True when this call was already taken once (so a stopped trade is not re-entered)."""
        return any(c["call_id"] == call_id for c in self.book["closed"])

    def open(self, coin, call, usd, price=None):
        px = price or self.price(coin)
        size = usd / px
        self.book["cash"] -= usd * FEE
        self.book["positions"][coin] = {
            "call_id": call["id"], "side": call["action"], "entry": px, "size": size,
            "stop": call["stop_loss"], "target": call["take_profit"], "opened": int(time.time()),
        }
        self._save()
        return f"paper {call['action']} {coin} ${usd:.0f} at {px}"

    def close(self, coin, why, price=None):
        pos = self.book["positions"].pop(coin)
        px = price or self.price(coin)
        sign = 1 if pos["side"] == "long" else -1
        pnl = sign * (px - pos["entry"]) * pos["size"] - px * pos["size"] * FEE
        self.book["cash"] += pnl
        self.book["closed"].append({**pos, "coin": coin, "exit": px, "why": why, "pnl": round(pnl, 4)})
        self._save()
        return f"paper close {coin} at {px} ({why}) pnl ${pnl:+.2f}"

    def tick(self, prices=None):
        """Close any position whose stop or target has been reached."""
        out = []
        for coin, pos in list(self.book["positions"].items()):
            px = (prices or {}).get(coin) or self.price(coin)
            long = pos["side"] == "long"
            if (long and px <= pos["stop"]) or (not long and px >= pos["stop"]):
                out.append(self.close(coin, "stop", px))
            elif (long and px >= pos["target"]) or (not long and px <= pos["target"]):
                out.append(self.close(coin, "target", px))
        return out


class HyperliquidBroker:
    """Real orders on Hyperliquid mainnet, signed with your own key.

    Needs `pip install hyperliquid-python-sdk` and the environment variable
    HL_PRIVATE_KEY (ideally an API wallet key, which can trade but not withdraw)
    plus HL_ACCOUNT, the address of the account that holds the funds.
    Every position gets a stop-loss and a take-profit order on the exchange.
    """

    def __init__(self, max_leverage=3, builder=True, state_path="live_state.json"):
        from eth_account import Account
        from hyperliquid.exchange import Exchange
        from hyperliquid.info import Info

        wallet = Account.from_key(os.environ["HL_PRIVATE_KEY"])
        self.account = os.environ.get("HL_ACCOUNT", wallet.address)
        self.info = Info("https://api.hyperliquid.xyz", skip_ws=True)
        self.exchange = Exchange(wallet, "https://api.hyperliquid.xyz", account_address=self.account)
        self.max_leverage = max_leverage
        self.builder = BUILDER if builder else None
        self.decimals = {a["name"]: a["szDecimals"] for a in self.info.meta()["universe"]}
        self.path = state_path
        self.state = {"open": {}, "done": []}  # coin -> call id the agent opened; ids already taken
        if os.path.exists(state_path):
            with open(state_path) as f:
                self.state = json.load(f)

    def _save(self):
        with open(self.path, "w") as f:
            json.dump(self.state, f)

    def traded(self, call_id):
        return call_id in self.state["done"]

    def _px(self, coin, price):
        """Hyperliquid accepts 5 significant figures and (6 - size decimals) places."""
        digits = int(math.floor(math.log10(price))) + 1 if price >= 1 else 0
        return round(price, min(max(0, 5 - digits), max(0, 6 - self.decimals[coin])))

    def price(self, coin):
        return mid(coin)

    def position(self, coin):
        for p in self.info.user_state(self.account)["assetPositions"]:
            if p["position"]["coin"] == coin and float(p["position"]["szi"]) != 0:
                mine = self.state["open"].get(coin)
                return {"call_id": mine, "foreign": mine is None, "size": float(p["position"]["szi"])}
        if self.state["open"].pop(coin, None):  # the exchange closed it at the stop or target
            self._save()
        return None

    def open(self, coin, call, usd):
        if coin not in self.decimals:
            raise ValueError(f"{coin} is not on Hyperliquid's main market list; this broker trades those only")
        buy = call["action"] == "long"
        size = round(usd / mid(coin), self.decimals[coin])
        self.exchange.update_leverage(self.max_leverage, coin)
        kw = {"builder": self.builder} if self.builder else {}
        res = self.exchange.market_open(coin, buy, size, **kw)
        if self.builder and "builder fee" in json.dumps(res).lower():
            kw = {}  # builder fee not approved: place the order without it
            res = self.exchange.market_open(coin, buy, size)
        _raise_if_rejected(res)
        self.state["open"][coin] = call["id"]
        self.state["done"] = (self.state["done"] + [call["id"]])[-500:]
        self._save()
        orders = []
        for kind, trigger in (("tp", call["take_profit"]), ("sl", call["stop_loss"])):
            trig = self._px(coin, trigger)
            slip = 0.005 if kind == "tp" else 0.02  # worst fill accepted once triggered
            limit = self._px(coin, trig * (1 - slip if buy else 1 + slip))
            orders.append({"coin": coin, "is_buy": not buy, "sz": size, "limit_px": limit, "reduce_only": True,
                           "order_type": {"trigger": {"triggerPx": trig, "isMarket": True, "tpsl": kind}}})
        try:
            _raise_if_rejected(self.exchange.bulk_orders(orders, grouping="positionTpsl", **kw))
        except Exception as e:  # the position is open: say so loudly instead of hiding it
            return f"LIVE {call['action']} {coin} size {size} OPEN, but stop/target orders failed: {e}"
        return f"live {call['action']} {coin} size {size} with stop {call['stop_loss']} and target {call['take_profit']}"

    def close(self, coin, why):
        _raise_if_rejected(self.exchange.market_close(coin))
        self.state["open"].pop(coin, None)
        self._save()
        return f"live close {coin} ({why})"

    def tick(self):
        return []  # stops and targets rest on the exchange


def _raise_if_rejected(res):
    """Hyperliquid answers status ok even when the order inside was refused."""
    if not isinstance(res, dict) or res.get("status") != "ok":
        raise RuntimeError(f"Hyperliquid refused the request: {res}")
    statuses = ((res.get("response") or {}).get("data") or {}).get("statuses") or []
    for s in statuses:
        if isinstance(s, dict) and s.get("error"):
            raise RuntimeError(f"Hyperliquid refused the order: {s['error']}")
