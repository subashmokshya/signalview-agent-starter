"""Jesse strategy that follows Signalview's signed calls.

Copy the Signalview/ folder into your project's strategies/ folder and add a
route with strategy "Signalview". Live and paper trading read the current call;
backtests read the signed ledger. Past record only, not a forecast; paper-trade first.
"""
from jesse import utils
from jesse.strategies import Strategy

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

SV_CLIENT = "jesse"


class Signalview(Strategy):
    sv_style = "swing"  # 4h calls: the default
    sv_pubkey = SV_PUBKEY  # pin the key; a changed key means no trades until you update it
    sv_fraction = 0.10  # share of the balance per position
    sv_ledger_pages = 5  # backtest history: 200 calls per page

    def _ledger(self):
        if "sv_ledger" not in self.vars:
            self.vars["sv_ledger"] = sv_ledger(sv_coin(self.symbol), self.sv_style, self.sv_pubkey,
                                               self.sv_ledger_pages)
        return self.vars["sv_ledger"]

    def _call(self):
        """The call that may be entered now and has not been traded yet, or None."""
        if self.is_live:
            call = sv_signal(sv_coin(self.symbol), self.sv_style, self.sv_pubkey)
        else:
            call = sv_call_at(self._ledger(), self.time)
        if not call or call["id"] in self.vars.get("sv_done", ()) or not sv_in_range(call, self.price):
            return None
        return call

    def should_long(self) -> bool:
        call = self._call()
        return bool(call and call["action"] == "long")

    def should_short(self) -> bool:
        call = self._call()
        return bool(call and call["action"] == "short")

    def _enter(self):
        call = self._call()
        qty = utils.size_to_qty(self.balance * self.sv_fraction, self.price, fee_rate=self.fee_rate)
        self.vars["sv_open"] = call["id"]
        self.vars["sv_done"] = (list(self.vars.get("sv_done", [])) + [call["id"]])[-500:]
        self.stop_loss = qty, call["stop_loss"]
        self.take_profit = qty, call["take_profit"]
        return qty

    def go_long(self):
        qty = self._enter()
        self.buy = qty, self.price

    def go_short(self):
        qty = self._enter()
        self.sell = qty, self.price

    def should_cancel_entry(self) -> bool:
        return True

    def update_position(self):
        """Close when the call this position was opened on has been replaced or resolved."""
        mine = self.vars.get("sv_open")
        if not mine:
            return
        if self.is_live:
            entry = sv_fetch_call(sv_coin(self.symbol), self.sv_style, self.sv_pubkey)
            ended = entry is not None and (entry["id"] != mine or entry.get("status") == "resolved")
        else:
            ended = sv_replaced(self._ledger(), mine, self.time)
        if ended:
            self.liquidate()

    def on_close_position(self, order, closed_trade=None):
        self.vars.pop("sv_open", None)
