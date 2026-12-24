"""Freqtrade strategy that follows Signalview's signed calls (Hyperliquid futures).

Copy this file to user_data/strategies/ and run with --strategy SignalviewStrategy.
Live and dry-run read the current call; backtests read the signed ledger.
Past record only, not a forecast; paper-trade (dry-run) first.
"""
import bisect
from datetime import datetime

from freqtrade.strategy import IStrategy, stoploss_from_absolute
from pandas import DataFrame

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

SV_CLIENT = "freqtrade"


def mark_latest(df, call):
    """Set enter_long/enter_short on the last candle when the call is still in range."""
    if call and len(df) and sv_in_range(call, float(df["close"].iloc[-1])):
        i = df.index[-1]
        df.loc[i, "enter_" + call["action"]] = 1
        df.loc[i, "enter_tag"] = call["id"]
    return df


def mark_ledger(df, calls, timeframe_ms):
    """Backtest helper: mark the candle in which each past call was issued.

    Freqtrade enters on the next candle's open, which must still be inside the
    call's one-bar window, so there is no look-ahead.
    """
    if not len(df) or not calls:
        return df
    opens = [int(d.timestamp() * 1000) for d in df["date"]]
    for c in calls:
        i = bisect.bisect_right(opens, c["issued_at_ms"]) - 1  # the candle open when the call came out
        if i < 0 or c["action"] not in ("long", "short") or c["issued_at_ms"] >= opens[i] + timeframe_ms:
            continue
        if c.get("valid_until_ms") and opens[i] + timeframe_ms <= c["valid_until_ms"] \
                and sv_in_range(c, float(df["close"].iloc[i])):
            df.loc[df.index[i], "enter_" + c["action"]] = 1
            df.loc[df.index[i], "enter_tag"] = c["id"]
    return df


class SignalviewStrategy(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "5m"  # how often to look; the calls themselves come from sv_style
    can_short = True
    process_only_new_candles = True
    startup_candle_count = 0
    minimal_roi = {"0": 100}  # exits come from the call's target, stop and end
    stoploss = -0.20  # hard backstop only; the call's stop is set in custom_stoploss
    use_custom_stoploss = True
    use_exit_signal = True

    sv_style = "swing"  # 4h calls: the default
    sv_pubkey = SV_PUBKEY  # pin the key; a changed key means no trades until you update it
    sv_ledger_pages = 5  # backtest history: 200 calls per page
    sv_leverage = 1.0

    _ledgers = {}

    def _backtesting(self):
        return self.dp.runmode.value in ("backtest", "hyperopt")

    def _ledger(self, coin):
        if coin not in self._ledgers:
            self._ledgers[coin] = sv_ledger(coin, self.sv_style, self.sv_pubkey, self.sv_ledger_pages)
        return self._ledgers[coin]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = 0
        dataframe["enter_short"] = 0
        dataframe["enter_tag"] = None
        coin = sv_coin(metadata["pair"])
        if self._backtesting():
            ms = {"m": 60_000, "h": 3_600_000, "d": 86_400_000}[self.timeframe[-1]] * int(self.timeframe[:-1])
            return mark_ledger(dataframe, self._ledger(coin), ms)
        if self.dp.runmode.value in ("live", "dry_run"):
            return mark_latest(dataframe, sv_signal(coin, self.sv_style, self.sv_pubkey))
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_short"] = 0
        return dataframe

    def _trade_call(self, trade, current_time):
        """(the call this trade was opened on, or None; True if that call has ended)."""
        coin = sv_coin(trade.pair)
        if self._backtesting():
            calls = self._ledger(coin)
            mine = next((c for c in calls if c["id"] == trade.enter_tag), None)
            return mine, sv_replaced(calls, trade.enter_tag, current_time.timestamp() * 1000)
        entry = sv_fetch_call(coin, self.sv_style, self.sv_pubkey)
        if entry is None:
            return None, False  # cannot read: keep the position and its stops
        if entry["id"] != trade.enter_tag:
            return None, True
        return {**entry["call"], "id": entry["id"]}, entry.get("status") == "resolved"

    def custom_exit(self, pair: str, trade, current_time: datetime, current_rate: float,
                    current_profit: float, **kwargs):
        call, ended = self._trade_call(trade, current_time)
        if ended:
            return "signalview_call_ended"
        if call and call.get("take_profit"):
            hit = current_rate <= call["take_profit"] if trade.is_short else current_rate >= call["take_profit"]
            if hit:
                return "signalview_target"
        return None

    def custom_stoploss(self, pair: str, trade, current_time: datetime, current_rate: float,
                        current_profit: float, after_fill: bool, **kwargs):
        call, _ = self._trade_call(trade, current_time)
        if not call or not call.get("stop_loss"):
            return None
        return stoploss_from_absolute(call["stop_loss"], current_rate, is_short=trade.is_short,
                                      leverage=trade.leverage)

    def leverage(self, pair: str, current_time: datetime, current_rate: float, proposed_leverage: float,
                 max_leverage: float, entry_tag, side: str, **kwargs) -> float:
        return min(self.sv_leverage, max_leverage)
