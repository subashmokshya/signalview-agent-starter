"""Pure mapping from a verified Signalview call to a Senpi signal dict. No I/O."""


def _f(v, default=0.0):
    """float() that tolerates strings and None (Senpi tools return numbers as strings)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def price_table(reply):
    """{COIN: price} from a market_get_prices reply, which may be a dict or a list (as crane reads it)."""
    rows = reply if isinstance(reply, list) else (reply.get("prices", reply) if isinstance(reply, dict) else [])
    out = {}
    if isinstance(rows, dict):
        rows = [{"asset": k, "price": v} for k, v in rows.items()]
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name = r.get("asset") or r.get("coin") or r.get("name")
        v = r.get("price", r.get("markPx", r.get("mid")))
        if isinstance(v, dict):
            v = v.get("price", v.get("markPx"))
        p = _f(v, None)
        if name and p:
            out[str(name).split(":", 1)[-1].upper()] = p
    return out


def to_signal(call, now_s, margin_pct, leverage, max_leverage=3):
    """One Senpi signal for an actionable call, or None.

    `call` is the signed body plus 'id' (adapter side: sv_actionable). The signal
    stays valid only for what is left of the call's one-bar entry window.
    """
    if not call or call.get("action") not in ("long", "short"):
        return None
    left = int(_f(call.get("valid_until_ms")) / 1000 - now_s)
    if left <= 0:
        return None
    lev = max(1, min(int(leverage), int(max_leverage)))
    return {
        "asset": call["coin"],
        "direction": "LONG" if call["action"] == "long" else "SHORT",
        "marginPct": float(margin_pct),
        "leverage": lev,
        "signal_id": call["id"],
        "valid_for_seconds": left,
        "data": {
            "callId": call["id"],
            "entry": _f(call.get("entry_ref")),
            "stop": _f(call.get("stop_loss")),
            "target": _f(call.get("take_profit")),
            "confidence": _f(call.get("confidence")),
            "style": str(call.get("style", "")),
        },
    }
