"""Poll Signalview and POST each verified, actionable call to a webhook URL.

    python relay.py --url https://example.com/hook --markets BTC ETH SOL
    python relay.py --url ... --template my_payload.json     # your own JSON shape
    python relay.py --url ... --format octobot --exchange hyperliquid --token PIN

Each call is posted once (ids are kept in --state). A failed POST is retried on
the next pass while the call is still actionable. Unsigned or altered calls, and
anything when Signalview cannot be read, are never posted.
Past record only, not a forecast; paper-trade first.
"""
import argparse
import os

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

SV_CLIENT = "webhook"

DEFAULT_TEMPLATE = {
    "source": "signalview", "symbol": "{coin}", "action": "{action}", "side": "{side}",
    "entry": "{entry}", "stop_loss": "{stop}", "take_profit": "{target}", "style": "{style}",
    "call_id": "{call_id}", "issued_at_ms": "{issued_at_ms}", "valid_until_ms": "{valid_until_ms}",
}


def fields(call):
    return {
        "coin": call["coin"], "action": call["action"], "side": "buy" if call["action"] == "long" else "sell",
        "entry": call["entry_ref"], "stop": call["stop_loss"], "target": call["take_profit"],
        "style": call["style"], "call_id": call["id"], "confidence": call.get("confidence"),
        "issued_at_ms": call["issued_at_ms"], "valid_until_ms": call["valid_until_ms"],
    }


def render(template, call):
    """Fill {placeholders} in every string of a JSON template.

    A string that is exactly one placeholder keeps the value's type (numbers stay numbers).
    """
    f = fields(call)
    if isinstance(template, dict):
        return {k: render(v, call) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, call) for v in template]
    if isinstance(template, str):
        key = template[1:-1]
        if template.startswith("{") and template.endswith("}") and key in f:
            return f[key]
        return template.format(**f)
    return template


def octobot_text(call, exchange="hyperliquid", symbol="{coin}/USDC:USDC", token=None):
    """OctoBot's TradingView-signal format: KEY=VALUE lines (see adapters/octobot/README.md)."""
    lines = [f"EXCHANGE={exchange}", f"SYMBOL={symbol.format(coin=call['coin'])}",
             f"SIGNAL={'buy' if call['action'] == 'long' else 'sell'}", "ORDER_TYPE=market",
             f"STOP_PRICE={call['stop_loss']}", f"TAKE_PROFIT_PRICE={call['take_profit']}",
             f"TAG=signalview-{call['id']}"]
    if token:
        lines.append(f"TOKEN={token}")
    return "\n".join(lines)


def post(url, data, content_type, headers=()):
    req = urllib.request.Request(url, data=data.encode(), method="POST", headers={
        "Content-Type": content_type, "User-Agent": sv_user_agent(), **dict(headers)})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status


def load_sent(path):
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return []


def step(args, sent, send=post, now=None):
    """One pass over the markets. Returns lines of text; adds posted ids to `sent`."""
    log = []
    for coin in args.markets:
        call = sv_signal(coin, args.style, args.pubkey, now)
        if not call or call["id"] in sent:
            continue
        if args.format == "octobot":
            data, ctype = octobot_text(call, args.exchange, args.symbol, args.token), "text/plain"
        else:
            data, ctype = json.dumps(render(args.template, call)), "application/json"
        try:
            send(args.url, data, ctype, args.header)
        except Exception as e:
            log.append(f"post failed for {coin} {call['id']}: {e}")
            continue
        sent.append(call["id"])
        log.append(f"posted {call['action']} {coin} {call['id']}")
    return log


def parse(argv=None, client="webhook"):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", required=True, help="where to POST")
    p.add_argument("--markets", nargs="+", default=["BTC", "ETH", "SOL"])
    p.add_argument("--style", default="swing", choices=list(SV_BAR_SECONDS))
    p.add_argument("--format", default="json", choices=["json", "octobot"])
    p.add_argument("--template", help="JSON file with {placeholders}; default: a flat call object")
    p.add_argument("--header", action="append", default=[], help="extra header, 'Name: value' (repeatable)")
    p.add_argument("--exchange", default="hyperliquid", help="octobot: EXCHANGE value")
    p.add_argument("--symbol", default="{coin}/USDC:USDC", help="octobot: SYMBOL pattern")
    p.add_argument("--token", default=os.environ.get("OCTOBOT_TOKEN"), help="octobot: webhook pin (TOKEN=)")
    p.add_argument("--pubkey", default=SV_PUBKEY, help="pinned Signalview signing key")
    p.add_argument("--state", default=f"{client}_sent.json", help="file of call ids already posted")
    p.add_argument("--every", type=int, default=300, help="seconds between passes")
    p.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    if a.template:
        with open(a.template) as f:
            a.template = json.load(f)
    else:
        a.template = DEFAULT_TEMPLATE
    a.header = [tuple(s.strip() for s in h.split(":", 1)) for h in a.header]
    return a


def main(argv=None):
    a = parse(argv, SV_CLIENT)
    sent = load_sent(a.state)
    while True:
        for line in step(a, sent) or ["nothing to post"]:
            print(time.strftime("%H:%M:%S"), line, flush=True)
        with open(a.state, "w") as f:
            json.dump(sent[-1000:], f)
        if a.once:
            break
        time.sleep(a.every)


if __name__ == "__main__":
    main()
