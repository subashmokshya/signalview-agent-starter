"""Hummingbot V2 directional controller that follows Signalview's signed calls.

Copy to controllers/directional_trading/signalview_v1.py, create a config with
`create --controller-config directional_trading.signalview_v1`, and run it with
scripts/v2_with_controllers.py. Past record only, not a forecast; paper-trade first.
"""
import asyncio
from decimal import Decimal
from typing import List

from pydantic import Field

from hummingbot.core.data_type.common import OrderType, PriceType, TradeType
from hummingbot.strategy_v2.controllers.directional_trading_controller_base import (
    DirectionalTradingControllerBase,
    DirectionalTradingControllerConfigBase,
)
from hummingbot.strategy_v2.executors.position_executor.data_types import (
    PositionExecutorConfig,
    TripleBarrierConfig,
)
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction, StopExecutorAction

# >>> signalview-lite (copied from adapters/_vendor/svlite.py by adapters/sync_vendor.py; edit it there) >>>
# Standard library plus PyNaCl or cryptography (either one) for the ed25519 check.
import hashlib
import json
import time
import urllib.parse
import urllib.request

SV_VERSION = "0.2"
SV_CLIENT = "adapter"  # each adapter sets its own name below this block
SV_BASE = "https://www.signalview.xyz"
SV_PUBKEY = "454dea91146d0f41a679b5f070ee1fe6d1b8c28eab72529d579d12460f5099de"  # current: /v1/pubkey
SV_BAR_SECONDS = {"flash": 900, "scalp": 3600, "swing": 14400, "position": 86400, "macro": 259200}
SV_CACHE_SECONDS = 180  # at most one read per market and style in this window
SV_FAIL_SECONDS = 60  # after a failed read, wait this long before trying again
_sv_cache = {}


def sv_user_agent():
    """Requests identify themselves so Signalview can count usage; no personal data is sent."""
    return f"signalview-starter/{SV_VERSION} ({SV_CLIENT})"


def sv_http_get(path, params, timeout=15):
    url = SV_BASE + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": sv_user_agent(), "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _sv_ed25519(pub, msg, sig):
    try:
        from nacl.signing import VerifyKey
    except ImportError:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return
    VerifyKey(pub).verify(msg, sig)


def sv_verify(entry, pubkey=SV_PUBKEY):
    """Same check as signalview.verify(): the call was signed by Signalview and not altered.

    Raises if not. Returns the signed body, parsed (use it, not the unsigned `call` copy).
    """
    body = entry["body"].encode()
    digest = hashlib.sha256(body).hexdigest()
    if digest != entry["hash"] or entry["id"] != "call_" + digest[:24]:
        raise ValueError("call hash does not match its body")
    _sv_ed25519(bytes.fromhex(pubkey), body, bytes.fromhex(entry["sig"]))
    return json.loads(entry["body"])


def sv_coin(pair):
    """'BTC/USDC:USDC', 'BTC-USD', 'BTC-USDT' or 'BTC' -> 'BTC'; keeps a dex prefix like 'xyz:'."""
    return pair.split("/")[0].split("-")[0]


def sv_fetch_call(symbol, style="swing", pubkey=SV_PUBKEY, now=None):
    """Latest verified call entry for one market, or None.

    None on a network error, an unsigned or altered call, or a call for another
    market or style: the adapter then does nothing (fails closed). Cached.
    """
    now = time.time() if now is None else now
    hit = _sv_cache.get((symbol, style))
    if hit and now - hit[0] < (SV_CACHE_SECONDS if hit[1] else SV_FAIL_SECONDS):
        return hit[1]
    try:
        data = sv_http_get("/v1/call", {"symbol": symbol, "style": style})
        entry = data.get("call") if data.get("ok") else None
        if entry:
            body = sv_verify(entry, pubkey)
            if body.get("coin", "").lower() != symbol.lower() or body.get("style") != style:
                entry = None
            else:
                entry = {**entry, "call": body}
    except Exception:
        entry = None
    _sv_cache[(symbol, style)] = (now, entry)
    return entry


def sv_actionable(entry, now=None):
    """The signed call (plus its id) if it may be entered now, else None.

    Needs status 'actionable', action long or short, a stop and a target, and
    now <= valid_until_ms (responses are cached, so the time is checked here too).
    """
    if not entry or entry.get("status") != "actionable":
        return None
    c = entry["call"]
    if c.get("action") not in ("long", "short") or not (c.get("stop_loss") and c.get("take_profit")):
        return None
    now = time.time() if now is None else now
    if not c.get("valid_until_ms") or now * 1000 > c["valid_until_ms"]:
        return None
    return {**c, "id": entry["id"]}


def sv_signal(symbol, style="swing", pubkey=SV_PUBKEY, now=None):
    """Shortcut: the actionable, verified call for a market, or None."""
    return sv_actionable(sv_fetch_call(symbol, style, pubkey, now), now)


def sv_in_range(call, price):
    """True when the price has not already passed the call's stop or target."""
    lo, hi = sorted((call["stop_loss"], call["take_profit"]))
    return lo < price < hi


def sv_ledger(symbol, style="swing", pubkey=SV_PUBKEY, pages=5):
    """Past calls of the default model for one market, oldest first, for backtests.

    Every entry is verified; one that fails is dropped. Each item is the signed
    body plus 'id' and 'outcome'. Empty list on a network error.
    """
    out, before = [], None
    try:
        for _ in range(pages):
            params = {"symbol": symbol, "style": style, "signal": "dna", "limit": 200}
            if before:
                params["before_seq"] = before
            data = sv_http_get("/v1/ledger", params, timeout=30)
            for e in data.get("entries", []):
                try:
                    body = sv_verify(e, pubkey)
                except Exception:
                    continue
                if body.get("coin", "").lower() == symbol.lower() and body.get("style") == style:
                    out.append({**body, "id": e["id"], "outcome": e.get("outcome")})
            before = data.get("next_before_seq")
            if not before:
                break
    except Exception:
        return []
    return sorted(out, key=lambda c: c["issued_at_ms"])


def sv_call_at(calls, t_ms):
    """In a backtest: the call that was actionable at time t_ms, or None."""
    live = None
    for c in calls:
        if c["issued_at_ms"] > t_ms:
            break
        live = c
    if live and live["action"] in ("long", "short") and live.get("valid_until_ms") \
            and t_ms <= live["valid_until_ms"] and live.get("stop_loss") and live.get("take_profit"):
        return live
    return None


def sv_replaced(calls, call_id, t_ms):
    """In a backtest: True once a newer call than call_id was issued at or before t_ms."""
    seen = False
    for c in calls:
        if c["issued_at_ms"] > t_ms:
            return False
        if seen:
            return True
        seen = c["id"] == call_id
    return False
# <<< signalview-lite <<<

SV_CLIENT = "hummingbot"


def signal_from_call(call, price):
    """+1 long, -1 short, 0 nothing, from an actionable verified call and the mid price."""
    if not call or not sv_in_range(call, price):
        return 0
    return 1 if call["action"] == "long" else -1


def barriers(call, price):
    """Stop and target of the call as fractions of the entry price (what TripleBarrierConfig expects)."""
    return (Decimal(str(abs(price - call["stop_loss"]) / price)),
            Decimal(str(abs(call["take_profit"] - price) / price)))


class SignalviewV1ControllerConfig(DirectionalTradingControllerConfigBase):
    controller_name: str = "signalview_v1"
    connector_name: str = "hyperliquid_perpetual"
    trading_pair: str = "BTC-USD"
    leverage: int = 1
    max_executors_per_side: int = 1
    sv_style: str = Field(default="swing", json_schema_extra={"prompt": "Signalview style (swing = 4h): ",
                                                              "prompt_on_new": True})
    sv_pubkey: str = SV_PUBKEY
    sv_time_limit: int = 0  # seconds; 0 = 30 signal bars, when Signalview closes an unresolved call


class SignalviewV1Controller(DirectionalTradingControllerBase):
    def __init__(self, config: SignalviewV1ControllerConfig, *args, **kwargs):
        self.config = config
        self._call = None  # the actionable call seen on the last update
        self._open_call_id = None  # the call our executor was opened on
        self._done = set()  # calls already traded (kept in memory only)
        self._entry = None  # the last verified entry, or None when the read failed
        super().__init__(config, *args, **kwargs)

    async def update_processed_data(self):
        coin = sv_coin(self.config.trading_pair)
        entry = await asyncio.to_thread(sv_fetch_call, coin, self.config.sv_style, self.config.sv_pubkey)
        call = sv_actionable(entry)
        price = float(self.market_data_provider.get_price_by_type(
            self.config.connector_name, self.config.trading_pair, PriceType.MidPrice))
        fresh = call if call and call["id"] not in self._done else None
        self._call = fresh
        self._entry = entry
        self.processed_data = {"signal": signal_from_call(fresh, price), "call": fresh}

    def get_executor_config(self, trade_type: TradeType, price: Decimal, amount: Decimal):
        call = self._call
        stop, target = barriers(call, float(price))
        self._open_call_id = call["id"]
        self._done.add(call["id"])
        return PositionExecutorConfig(
            timestamp=self.market_data_provider.time(),
            connector_name=self.config.connector_name,
            trading_pair=self.config.trading_pair,
            side=trade_type,
            entry_price=price,
            amount=amount,
            triple_barrier_config=TripleBarrierConfig(
                stop_loss=stop, take_profit=target,
                time_limit=self.config.sv_time_limit or 30 * SV_BAR_SECONDS[self.config.sv_style],
                open_order_type=OrderType.MARKET, take_profit_order_type=OrderType.MARKET,
                stop_loss_order_type=OrderType.MARKET, time_limit_order_type=OrderType.MARKET),
            leverage=self.config.leverage,
        )

    def stop_actions_proposal(self) -> List[ExecutorAction]:
        """Stop our executors once the call they follow has been replaced or resolved."""
        entry = self._entry
        if not self._open_call_id or entry is None:
            return []  # nothing open, or the read failed: leave the barriers in charge
        if entry["id"] == self._open_call_id and entry.get("status") != "resolved":
            return []
        self._open_call_id = None
        active = self.filter_executors(executors=self.executors_info, filter_func=lambda x: x.is_active)
        return [StopExecutorAction(controller_id=self.config.id, executor_id=e.id) for e in active]

    def to_format_status(self) -> List[str]:
        call = self.processed_data.get("call")
        if not call:
            return ["Signalview: no actionable call"]
        return [f"Signalview: {call['action']} entry {call['entry_ref']} stop {call['stop_loss']} "
                f"target {call['take_profit']} ({call['id']})"]
