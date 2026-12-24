"""Tiny Signalview client: read a signed call and check its signature yourself.

No API key. Docs: https://www.signalview.xyz/agent-api.md
"""
import hashlib
import json

import requests
from nacl.signing import VerifyKey

BASE = "https://www.signalview.xyz/api/signals"
VERSION = "0.2"  # the one version constant; adapters/sync_vendor.py copies it into the adapters
CLIENT = "python"  # who is calling: agent.py sets "agent", each adapter its own name
STYLES = {"flash": "15m", "scalp": "1h", "swing": "4h", "position": "1d", "macro": "3d"}


def user_agent(client=None):
    """Requests identify themselves so Signalview can count usage; no personal data is sent."""
    return f"signalview-starter/{VERSION} ({client or CLIENT})"


def _get(op, **params):
    r = requests.get(BASE, params={"op": op, **params}, headers={"User-Agent": user_agent()}, timeout=30)
    r.raise_for_status()
    return r.json()


def get_call(symbol, style="swing"):
    """Latest call for one market and style, or None when there is none yet.

    Returns the ledger entry: id, seq, hash, sig, body (the exact signed text),
    call (the same body parsed), status and, once closed, outcome.
    """
    data = _get("agent_call", symbol=symbol, style=style)
    if not data.get("ok") or not data.get("call"):
        return None
    entry = data["call"]
    entry["pubkey"] = data["pubkey"]
    return entry


def get_feed(style="swing", limit=30, only_actionable=False):
    """One row per market: action, entry, stop, target, status, live record."""
    params = {"style": style, "limit": limit}
    if only_actionable:
        params["only_actionable"] = 1
    return _get("agent_feed", **params).get("markets", [])


def track_record(symbol=None, style=None):
    """Win rate and returns of resolved calls. Live results, not a backtest."""
    params = {k: v for k, v in {"symbol": symbol, "style": style}.items() if v}
    return _get("agent_record", **params)["track_record"]


def verify(entry, pubkey=None):
    """Check a call was signed by Signalview and not altered. Raises if not.

    `pubkey` should be a key you pinned earlier (see README); it falls back to
    the key the API sent with the call.
    """
    body = entry["body"].encode()
    digest = hashlib.sha256(body).hexdigest()
    if digest != entry["hash"] or entry["id"] != "call_" + digest[:24]:
        raise ValueError("call hash does not match its body")
    VerifyKey(bytes.fromhex(pubkey or entry["pubkey"])).verify(body, bytes.fromhex(entry["sig"]))
    return json.loads(entry["body"])
