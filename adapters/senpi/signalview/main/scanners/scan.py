"""Signalview follower: emits Signalview's verified, actionable calls as Senpi signals.

Per tick: read the strategy's held coins (read-only MCP), then for each coin in
`universe` read the current Signalview call over HTTPS (cached, signature
checked against a pinned key) and emit it when it is actionable and the coin is
not already held. Any read failure means no signal for that coin.
Past record only, not a forecast; simulate first.
"""
import sys

import scoring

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

SV_CLIENT = "senpi"


def _held(ctx):
    """Coins with an open position, or None when the account cannot be read."""
    try:
        ch = ctx.senpi_mcp.call_tool("strategy_get_clearinghouse_state", {"strategy_wallet": ctx.wallet})
    except Exception as exc:  # noqa: BLE001
        print(f"[signalview.scan] clearinghouse read failed: {exc!r}", file=sys.stderr)
        return None
    data = ch.get("data", ch) if isinstance(ch, dict) else None
    if not isinstance(data, dict):
        return None
    held = set()
    for section in ("main", "xyz"):
        s = data.get(section, {})
        for ap in (s.get("assetPositions", []) if isinstance(s, dict) else []):
            pos = ap.get("position", ap) if isinstance(ap, dict) else {}
            if scoring._f(pos.get("szi", 0)) != 0:
                held.add(str(pos.get("coin", "")).upper())
    return held


def scan(inputs, ctx):
    universe = [str(a) for a in inputs.get("universe", ["BTC", "ETH", "SOL"])]
    style = str(inputs.get("style", "swing"))
    pubkey = str(inputs.get("pubkey", SV_PUBKEY))
    margin_pct = float(inputs.get("marginPct", 10))
    leverage = int(inputs.get("leverage", 2))
    max_leverage = int(inputs.get("maxLeverage", 3))
    prices = None

    held = _held(ctx)
    if held is None:
        return []
    out = []
    for coin in universe:
        if coin.upper() in held:
            continue
        call = sv_signal(coin, style, pubkey)
        if not call:
            continue
        if prices is None:
            try:
                prices = scoring.price_table(ctx.senpi_mcp.call_tool("market_get_prices", {"assets": universe}))
            except Exception as exc:  # noqa: BLE001
                print(f"[signalview.scan] price read failed: {exc!r}", file=sys.stderr)
                return []
        px = prices.get(coin.split(":", 1)[-1].upper())
        if not px or not sv_in_range(call, px):
            continue  # no price, or the market already ran past the stop or the target
        sig = scoring.to_signal(call, time.time(), margin_pct, leverage, max_leverage)
        if sig:
            print(f"[signalview.scan] EMIT {coin} {sig['direction']} {sig['signal_id']}", file=sys.stderr)
            out.append(sig)
    return out
