"""Adapter tests. No network, no framework installs: frameworks are stubbed.

    python -m pytest -q
"""
import asyncio
import hashlib
import importlib.util
import json
import os
import sys
import time
import types
import unittest
from unittest import mock

from nacl.signing import SigningKey

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADAPTERS = os.path.join(ROOT, "adapters")
sys.path.insert(0, ROOT)
import signalview  # noqa: E402

KEY = SigningKey.generate()
PUB = KEY.verify_key.encode().hex()
NOW = 1_800_000_000.0  # seconds
BAR = 4 * 3600


def entry(action="long", coin="BTC", style="swing", status="actionable", issued=NOW - 60,
          stop=90.0, target=120.0, key=KEY):
    body = json.dumps({
        "action": action, "coin": coin, "style": style, "entry_ref": 100.0, "confidence": 0.6,
        "stop_loss": stop if action != "flat" else None, "take_profit": target if action != "flat" else None,
        "issued_at_ms": int(issued * 1000), "valid_until_ms": int((issued + BAR) * 1000),
        "stream": f"{coin}USDT|{style}|dna",
    }, sort_keys=True, separators=(",", ":"))
    h = hashlib.sha256(body.encode()).hexdigest()
    return {"id": "call_" + h[:24], "seq": 1, "hash": h, "sig": key.sign(body.encode()).signature.hex(),
            "body": body, "call": json.loads(body), "status": status, "outcome": None}


def stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


def load(rel, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ADAPTERS, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeAPI:
    """Stands in for sv_http_get: serves one entry per coin and counts reads."""

    def __init__(self, mod, calls=None, ledger=None, fail=False):
        self.calls, self.ledger, self.fail, self.reads = calls or {}, ledger or [], fail, 0
        mod.sv_http_get = self
        mod._sv_cache.clear()

    def __call__(self, path, params, timeout=15):
        self.reads += 1
        if self.fail:
            raise OSError("network down")
        if path == "/v1/ledger":
            return {"ok": True, "entries": self.ledger, "next_before_seq": None}
        e = self.calls.get(params["symbol"])
        return {"ok": True, "call": json.loads(json.dumps(e)) if e else None}


# ---------------------------------------------------------------- shared core

class TestCore(unittest.TestCase):
    def setUp(self):
        self.sv = load("_vendor/svlite.py", "svlite")

    def test_verify_matches_signalview_verify(self):
        good = entry()
        self.assertEqual(self.sv.sv_verify(good, PUB), signalview.verify({**good, "pubkey": PUB}, PUB))
        altered = entry()
        altered["body"] = altered["body"].replace("long", "short")
        forged = entry(key=SigningKey.generate())
        for bad in (altered, forged):
            with self.assertRaises(Exception):
                self.sv.sv_verify(bad, PUB)
            with self.assertRaises(Exception):
                signalview.verify({**bad, "pubkey": PUB}, PUB)

    def test_vendored_copies_are_in_sync_and_versioned(self):
        sys.path.insert(0, ADAPTERS)
        import sync_vendor
        self.assertEqual(sync_vendor.main(check=True), 0, "run: python adapters/sync_vendor.py")
        self.assertEqual(self.sv.SV_VERSION, signalview.VERSION)

    def test_user_agent_header_is_sent(self):
        seen = {}

        class Resp:
            status = 200

            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen["ua"] = req.get_header("User-agent")
            return Resp()

        self.sv.SV_CLIENT = "freqtrade"
        with mock.patch("urllib.request.urlopen", urlopen):
            self.sv.sv_http_get("/v1/call", {"symbol": "BTC"})
        self.assertEqual(seen["ua"], f"signalview-starter/{signalview.VERSION} (freqtrade)")

    def test_starter_client_sends_user_agent(self):
        with mock.patch("signalview.requests.get") as get:
            get.return_value.json.return_value = {"ok": True, "markets": []}
            signalview.CLIENT = "agent"
            signalview.get_feed()
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"],
                         f"signalview-starter/{signalview.VERSION} (agent)")

    def test_cache_and_fail_closed(self):
        api = FakeAPI(self.sv, {"BTC": entry()})
        self.assertIsNotNone(self.sv.sv_signal("BTC", "swing", PUB, NOW))
        self.sv.sv_signal("BTC", "swing", PUB, NOW + 60)
        self.assertEqual(api.reads, 1, "second read inside the cache window must not hit the API")
        self.sv.sv_signal("BTC", "swing", PUB, NOW + self.sv.SV_CACHE_SECONDS + 1)
        self.assertEqual(api.reads, 2)

        api = FakeAPI(self.sv, fail=True)
        self.assertIsNone(self.sv.sv_signal("BTC", "swing", PUB, NOW))
        self.sv.sv_signal("BTC", "swing", PUB, NOW + 10)
        self.assertEqual(api.reads, 1, "a failed read is not retried at once")

    def test_refuses_forged_altered_and_wrong_market(self):
        altered = entry()
        altered["body"] = altered["body"].replace("90.0", "80.0")
        for bad in (entry(key=SigningKey.generate()), altered, entry(coin="ETH"), entry(style="scalp")):
            FakeAPI(self.sv, {"BTC": bad})
            self.assertIsNone(self.sv.sv_signal("BTC", "swing", PUB, NOW))

    def test_only_actionable(self):
        for e in (entry(status="open"), entry("flat"), entry(issued=NOW - BAR - 1)):
            FakeAPI(self.sv, {"BTC": e})
            self.assertIsNone(self.sv.sv_signal("BTC", "swing", PUB, NOW))

    def test_unsigned_copy_is_ignored(self):
        e = entry()
        e["call"]["action"] = "short"  # tampered unsigned copy; the signed body still says long
        FakeAPI(self.sv, {"BTC": e})
        self.assertEqual(self.sv.sv_signal("BTC", "swing", PUB, NOW)["action"], "long")

    def test_backtest_helpers(self):
        a, b = entry(issued=NOW - 10 * BAR), entry("short", issued=NOW - 2 * BAR, stop=110, target=80)
        FakeAPI(self.sv, ledger=[b, a, entry(key=SigningKey.generate(), issued=NOW - 5 * BAR)])
        calls = self.sv.sv_ledger("BTC", "swing", PUB, pages=1)
        self.assertEqual([c["id"] for c in calls], [a["id"], b["id"]], "forged entry dropped, oldest first")
        self.assertEqual(self.sv.sv_call_at(calls, (NOW - 10 * BAR + 60) * 1000)["id"], a["id"])
        self.assertIsNone(self.sv.sv_call_at(calls, (NOW - 8 * BAR) * 1000), "window over")
        self.assertFalse(self.sv.sv_replaced(calls, a["id"], (NOW - 3 * BAR) * 1000))
        self.assertTrue(self.sv.sv_replaced(calls, a["id"], (NOW - 2 * BAR) * 1000))

    def test_coin_mapping(self):
        for pair in ("BTC/USDC:USDC", "BTC-USD", "BTC-USDT", "BTC"):
            self.assertEqual(self.sv.sv_coin(pair), "BTC")


# ---------------------------------------------------------------- freqtrade

def load_freqtrade():
    class IStrategy:
        def __init__(self, config=None):
            self.config = config or {}

    def stoploss_from_absolute(stop_rate, current_rate, is_short=False, leverage=1.0):
        return ("abs", stop_rate, current_rate, is_short, leverage)

    stub("freqtrade")
    stub("freqtrade.strategy", IStrategy=IStrategy, stoploss_from_absolute=stoploss_from_absolute)
    return load("freqtrade/SignalviewStrategy.py", "sv_freqtrade")


try:
    import pandas as pd
except ImportError:  # pragma: no cover
    pd = None


@unittest.skipIf(pd is None, "pandas not installed")
class TestFreqtrade(unittest.TestCase):
    def setUp(self):
        self.m = load_freqtrade()
        self.s = self.m.SignalviewStrategy()
        self.s.sv_pubkey = PUB
        self.s._ledgers = {}
        self.s.dp = types.SimpleNamespace(runmode=types.SimpleNamespace(value=None))
        self.s.dp.runmode.value = "dry_run"

    def df(self, close=100.0, n=3, start=NOW - 3 * 300):
        dates = pd.to_datetime([(start + i * 300) * 1000 for i in range(n)], unit="ms", utc=True)
        return pd.DataFrame({"date": dates, "close": [close] * n})

    def test_entry_from_live_call(self):
        FakeAPI(self.m, {"BTC": entry("short", stop=110, target=80)})
        with mock.patch.object(self.m.time, "time", return_value=NOW):
            out = self.s.populate_entry_trend(self.df(), {"pair": "BTC/USDC:USDC"})
        self.assertEqual(out["enter_short"].tolist(), [0, 0, 1])
        self.assertEqual(out["enter_long"].sum(), 0)
        self.assertTrue(out["enter_tag"].iloc[-1].startswith("call_"))

    def test_no_entry_past_stop_or_on_network_error(self):
        FakeAPI(self.m, {"BTC": entry()})
        with mock.patch.object(self.m.time, "time", return_value=NOW):
            out = self.s.populate_entry_trend(self.df(close=89.0), {"pair": "BTC/USDC:USDC"})
        self.assertEqual(out["enter_long"].sum(), 0)
        FakeAPI(self.m, fail=True)
        out = self.s.populate_entry_trend(self.df(), {"pair": "BTC/USDC:USDC"})
        self.assertEqual(out["enter_long"].sum() + out["enter_short"].sum(), 0)

    def test_ledger_column_has_no_lookahead(self):
        c = entry(issued=NOW - 150)  # inside the second-to-last 5m candle
        df = self.df(n=4, start=NOW - 3 * 300)
        out = self.m.mark_ledger(df.assign(enter_long=0, enter_short=0, enter_tag=None),
                                 [self.s_body(c)], 300_000)
        self.assertEqual(out["enter_long"].tolist(), [0, 0, 1, 0])

    def s_body(self, e):
        return {**json.loads(e["body"]), "id": e["id"]}

    def test_exit_when_call_replaced_and_stop_from_call(self):
        first = entry()
        FakeAPI(self.m, {"BTC": first})
        trade = types.SimpleNamespace(pair="BTC/USDC:USDC", enter_tag=first["id"], is_short=False, leverage=1.0)
        t = time
        self.assertIsNone(self.s.custom_exit("BTC/USDC:USDC", trade, None, 100.0, 0.0))
        self.assertEqual(self.s.custom_stoploss("BTC/USDC:USDC", trade, None, 100.0, 0.0, False),
                         ("abs", 90.0, 100.0, False, 1.0))
        self.assertEqual(self.s.custom_exit("BTC/USDC:USDC", trade, None, 121.0, 0.0), "signalview_target")
        FakeAPI(self.m, {"BTC": entry("flat", issued=t.time())})
        self.assertEqual(self.s.custom_exit("BTC/USDC:USDC", trade, None, 100.0, 0.0), "signalview_call_ended")
        FakeAPI(self.m, fail=True)
        self.assertIsNone(self.s.custom_exit("BTC/USDC:USDC", trade, None, 100.0, 0.0), "no read: hold")


# ---------------------------------------------------------------- jesse

def load_jesse():
    class Strategy:
        def __init__(self):
            self.vars, self.buy, self.sell, self.stop_loss, self.take_profit = {}, None, None, None, None
            self.liquidated = False

        def liquidate(self):
            self.liquidated = True

    stub("jesse")
    stub("jesse.strategies", Strategy=Strategy)
    utils = stub("jesse.utils", size_to_qty=lambda usd, price, precision=3, fee_rate=0: round(usd / price, precision))
    sys.modules["jesse"].utils = utils
    return load("jesse/Signalview/__init__.py", "sv_jesse")


class TestJesse(unittest.TestCase):
    def setUp(self):
        self.m = load_jesse()
        s = self.m.Signalview()
        s.sv_pubkey, s.symbol, s.price, s.balance, s.fee_rate, s.is_live = PUB, "BTC-USDT", 100.0, 1000.0, 0.0, True
        self.s = s

    def test_long_then_no_reentry_then_exit_on_new_call(self):
        first = entry()
        FakeAPI(self.m, {"BTC": first})
        self.assertTrue(self.s.should_long())
        self.assertFalse(self.s.should_short())
        self.s.go_long()
        self.assertEqual(self.s.buy, (1.0, 100.0))
        self.assertEqual(self.s.stop_loss, (1.0, 90.0))
        self.assertEqual(self.s.take_profit, (1.0, 120.0))
        self.assertFalse(self.s.should_long(), "the same call is not taken twice")
        self.s.update_position()
        self.assertFalse(self.s.liquidated)
        FakeAPI(self.m, {"BTC": entry("flat")})
        self.s.update_position()
        self.assertTrue(self.s.liquidated)

    def test_short_and_fail_closed(self):
        FakeAPI(self.m, {"BTC": entry("short", stop=110, target=80)})
        self.assertTrue(self.s.should_short())
        FakeAPI(self.m, fail=True)
        self.assertFalse(self.s.should_short())

    def test_backtest_uses_ledger(self):
        e = entry(issued=NOW - 600)
        FakeAPI(self.m, ledger=[e])
        self.s.is_live, self.s.time = False, int(NOW * 1000)
        self.assertTrue(self.s.should_long())
        self.s.time = int((NOW + BAR) * 1000)
        self.assertFalse(self.s.should_long(), "past the one-bar window")


# ---------------------------------------------------------------- hummingbot

def load_hummingbot():
    class Base:
        def __init__(self, config, *a, **k):
            self.config = config
            self.processed_data = {}
            self.executors_info = []

        def filter_executors(self, executors=None, filter_func=None):
            return [e for e in executors if filter_func(e)]

    class Rec:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    common = types.SimpleNamespace(MARKET="MARKET", LIMIT="LIMIT")
    stub("hummingbot")
    stub("hummingbot.core.data_type.common", OrderType=common, PriceType=types.SimpleNamespace(MidPrice="mid"),
         TradeType=types.SimpleNamespace(BUY="BUY", SELL="SELL"))
    stub("hummingbot.strategy_v2.controllers.directional_trading_controller_base",
         DirectionalTradingControllerBase=Base, DirectionalTradingControllerConfigBase=object)
    stub("hummingbot.strategy_v2.executors.position_executor.data_types",
         PositionExecutorConfig=Rec, TripleBarrierConfig=Rec)
    stub("hummingbot.strategy_v2.models.executor_actions", ExecutorAction=Rec, StopExecutorAction=Rec)
    try:
        import pydantic  # noqa: F401
    except ImportError:
        stub("pydantic", Field=lambda default=None, **k: default)
    return load("hummingbot/signalview_v1.py", "sv_hummingbot")


class TestHummingbot(unittest.TestCase):
    def setUp(self):
        self.m = load_hummingbot()
        cfg = types.SimpleNamespace(id="sv1", connector_name="hyperliquid_perpetual", trading_pair="BTC-USD",
                                    leverage=1, sv_style="swing", sv_pubkey=PUB, sv_time_limit=0)
        self.c = self.m.SignalviewV1Controller(cfg)
        self.c.market_data_provider = types.SimpleNamespace(get_price_by_type=lambda *a: 100.0, time=lambda: NOW)

    def test_signal_mapping(self):
        long_, short = self.m.sv_actionable(entry()), None
        self.assertEqual(self.m.signal_from_call(long_, 100.0), 1)
        self.assertEqual(self.m.signal_from_call(long_, 125.0), 0)
        self.assertEqual(self.m.signal_from_call(short, 100.0), 0)
        stop, target = self.m.barriers(long_, 100.0)
        self.assertEqual((float(stop), float(target)), (0.1, 0.2))

    def test_controller_flow(self):
        first = entry("short", stop=110, target=80)
        FakeAPI(self.m, {"BTC": first})
        asyncio.run(self.c.update_processed_data())
        self.assertEqual(self.c.processed_data["signal"], -1)
        cfg = self.c.get_executor_config("SELL", 100.0, 1)
        self.assertEqual(float(cfg.triple_barrier_config.stop_loss), 0.1)
        self.assertEqual(cfg.triple_barrier_config.time_limit, 30 * BAR)
        asyncio.run(self.c.update_processed_data())
        self.assertEqual(self.c.processed_data["signal"], 0, "a traded call is not signalled again")
        self.c.executors_info = [types.SimpleNamespace(id="ex1", is_active=True)]
        self.assertEqual(self.c.stop_actions_proposal(), [])
        FakeAPI(self.m, {"BTC": entry("flat")})
        asyncio.run(self.c.update_processed_data())
        stops = self.c.stop_actions_proposal()
        self.assertEqual([s.executor_id for s in stops], ["ex1"])


# ---------------------------------------------------------------- senpi

SENPI_TOP_LEVEL = {"asset", "direction", "marginPct", "leverage", "data", "valid_for_seconds", "signal_id",
                   "signal_type", "intent", "reducePct", "addMarginMultiple"}


class FakeMCP:
    def __init__(self, held=(), fail=False):
        self.held, self.fail, self.tools = held, fail, []

    def call_tool(self, name, args):
        self.tools.append(name)
        if self.fail:
            raise RuntimeError("mcp down")
        if name == "strategy_get_clearinghouse_state":
            return {"main": {"assetPositions": [{"position": {"coin": c, "szi": "1"}} for c in self.held]}}
        if name == "market_get_prices":
            return {"prices": {"BTC": "100", "ETH": "100"}}
        raise AssertionError(name)


class TestSenpi(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ADAPTERS, "senpi", "signalview", "main", "scanners"))
        sys.modules.pop("scoring", None)
        self.m = load("senpi/signalview/main/scanners/scan.py", "sv_senpi")

    def ctx(self, **kw):
        return types.SimpleNamespace(senpi_mcp=FakeMCP(**kw), state=None, wallet="0xabc", dry_run=False)

    def test_emits_contract_shape(self):
        FakeAPI(self.m, {"BTC": entry(issued=time.time() - 60), "ETH": entry("flat")})
        out = self.m.scan({"universe": ["BTC", "ETH"], "pubkey": PUB}, self.ctx())
        self.assertEqual(len(out), 1)
        sig = out[0]
        self.assertTrue(set(sig) <= SENPI_TOP_LEVEL)
        self.assertEqual((sig["asset"], sig["direction"], sig["leverage"]), ("BTC", "LONG", 2))
        self.assertTrue(0 < sig["valid_for_seconds"] <= BAR)
        try:
            import yaml
        except ImportError:
            return
        with open(os.path.join(ADAPTERS, "senpi", "signalview", "main", "runtime.yaml")) as f:
            rt = yaml.safe_load(f)
        schema = rt["scanners"][1]["signal_data_schema"]
        self.assertEqual(set(sig["data"]), set(schema))
        self.assertEqual(rt["name"], "signalview-main")
        self.assertEqual(rt["group"], "signalview")

    def test_skips_held_and_fails_closed(self):
        FakeAPI(self.m, {"BTC": entry(issued=time.time() - 60)})
        self.assertEqual(self.m.scan({"universe": ["BTC"], "pubkey": PUB}, self.ctx(held=["BTC"])), [])
        self.assertEqual(self.m.scan({"universe": ["BTC"], "pubkey": PUB}, self.ctx(fail=True)), [])
        FakeAPI(self.m, fail=True)
        self.assertEqual(self.m.scan({"universe": ["BTC"], "pubkey": PUB}, self.ctx()), [])

    def test_leverage_is_clamped(self):
        sig = self.m.scoring.to_signal({**self.m.sv_actionable(entry(issued=NOW - 60), NOW)}, NOW, 10, 20, 3)
        self.assertEqual(sig["leverage"], 3)


# ---------------------------------------------------------------- webhook / octobot

class TestRelay(unittest.TestCase):
    def setUp(self):
        self.m = load("webhook/relay.py", "sv_relay")
        self.args = self.m.parse(["--url", "http://hook", "--markets", "BTC", "ETH", "--pubkey", PUB,
                                  "--state", ""])
        self.posts = []

    def send(self, url, data, ctype, headers):
        self.posts.append((url, data, ctype))

    def test_posts_verified_actionable_once(self):
        FakeAPI(self.m, {"BTC": entry(), "ETH": entry(coin="ETH", key=SigningKey.generate())})
        sent = []
        self.m.step(self.args, sent, self.send, NOW)
        self.m.step(self.args, sent, self.send, NOW)
        self.assertEqual(len(self.posts), 1, "forged ETH never posted; BTC posted once")
        body = json.loads(self.posts[0][1])
        self.assertEqual((body["symbol"], body["action"], body["stop_loss"]), ("BTC", "long", 90.0))
        self.assertIsInstance(body["take_profit"], float)

    def test_failed_post_is_retried(self):
        FakeAPI(self.m, {"BTC": entry()})
        sent = []

        def boom(*a):
            raise OSError("receiver down")
        self.m.step(self.args, sent, boom, NOW)
        self.assertEqual(sent, [])
        self.m.step(self.args, sent, self.send, NOW)
        self.assertEqual(len(self.posts), 1)

    def test_template(self):
        tpl = {"ticker": "{coin}USD", "orders": [{"stop": "{stop}", "note": "sv {call_id}"}]}
        out = self.m.render(tpl, self.m.sv_actionable(entry(), NOW))
        self.assertEqual(out["ticker"], "BTCUSD")
        self.assertEqual(out["orders"][0]["stop"], 90.0)
        self.assertTrue(out["orders"][0]["note"].startswith("sv call_"))

    def test_octobot_format_parses_like_octobot(self):
        text = self.m.octobot_text(self.m.sv_actionable(entry("short", stop=110, target=80), NOW), token="123")
        # same parsing rule as OctoBot's TradingViewSignalsTradingMode.parse_signal_data
        parsed = dict(line.split("=", 1) for line in text.split("\n") if line.strip())
        self.assertEqual(parsed["EXCHANGE"], "hyperliquid")
        self.assertEqual(parsed["SYMBOL"], "BTC/USDC:USDC")
        self.assertEqual(parsed["SIGNAL"], "sell")
        self.assertEqual(parsed["STOP_PRICE"], "110")
        self.assertEqual(parsed["TAKE_PROFIT_PRICE"], "80")
        self.assertEqual(parsed["TOKEN"], "123")

    def test_octobot_wrapper_names_itself(self):
        sys.path.insert(0, os.path.join(ADAPTERS, "webhook"))
        load("octobot/octobot_relay.py", "sv_octobot")
        self.assertTrue(sys.modules["relay"].sv_user_agent().endswith("(octobot)"))

    def test_adapters_identify_themselves(self):
        for mod, name in ((self.m, "webhook"), (load_jesse(), "jesse"), (load_hummingbot(), "hummingbot")):
            self.assertEqual(mod.sv_user_agent(), f"signalview-starter/{signalview.VERSION} ({name})")


if __name__ == "__main__":
    unittest.main()
