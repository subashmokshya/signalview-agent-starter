"""Runs without the network: python -m unittest discover tests"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

from nacl.signing import SigningKey

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agent  # noqa: E402
import signalview  # noqa: E402
from brokers import PaperBroker  # noqa: E402

KEY = SigningKey.generate()
PUB = KEY.verify_key.encode().hex()


def entry(action="long", status="actionable", n=1, stop=90.0, target=120.0):
    body = json.dumps({"action": action, "stop_loss": stop, "take_profit": target, "seq": n}, sort_keys=True)
    h = hashlib.sha256(body.encode()).hexdigest()
    return {"id": "call_" + h[:24], "hash": h, "sig": KEY.sign(body.encode()).signature.hex(),
            "body": body, "call": json.loads(body), "status": status, "pubkey": PUB}


class Fake(PaperBroker):
    now = 100.0

    def price(self, coin):
        return self.now


class T(unittest.TestCase):
    def setUp(self):
        self.b = Fake(os.path.join(tempfile.mkdtemp(), "book.json"))
        self.now = entry()
        signalview.get_call = lambda coin, style="swing": self.now

    def run_step(self):
        return agent.step(self.b, ["X"], "swing", 1000, PUB)

    def test_verify(self):
        self.assertEqual(signalview.verify(entry(), PUB)["action"], "long")
        bad = entry()
        bad["body"] = bad["body"].replace("long", "short")
        with self.assertRaises(ValueError):
            signalview.verify(bad, PUB)
        forged = entry()
        with self.assertRaises(Exception):
            signalview.verify(forged, SigningKey.generate().verify_key.encode().hex())

    def test_forged_call_is_not_traded(self):
        self.now = entry()
        self.now["sig"] = "00" * 64
        with self.assertRaises(Exception):
            self.run_step()
        self.assertIsNone(self.b.position("X"))

    def test_open_once_then_hold(self):
        self.run_step()
        self.run_step()
        self.assertEqual(self.b.position("X")["side"], "long")
        self.assertEqual(len(self.b.book["closed"]), 0)

    def test_late_call_is_skipped(self):
        self.now = entry(status="open")
        self.run_step()
        self.assertIsNone(self.b.position("X"))

    def test_stop_closes_and_does_not_reenter(self):
        self.run_step()
        self.b.now = 89.0
        self.run_step()
        self.assertIsNone(self.b.position("X"))
        c = self.b.book["closed"][0]
        self.assertEqual(c["why"], "stop")
        self.assertAlmostEqual(c["pnl"], -110 - 890 * 0.00045, places=3)
        self.b.now = 100.0
        self.run_step()
        self.assertIsNone(self.b.position("X"))

    def test_short_target(self):
        self.now = entry("short", stop=110.0, target=80.0)
        self.run_step()
        self.b.now = 79.0
        self.run_step()
        self.assertEqual(self.b.book["closed"][0]["why"], "target")
        self.assertGreater(self.b.book["closed"][0]["pnl"], 0)

    def test_new_call_flips(self):
        self.run_step()
        self.now = entry("short", n=2, stop=110.0, target=80.0)
        self.run_step()
        self.assertEqual(self.b.position("X")["side"], "short")
        self.assertEqual(self.b.book["closed"][0]["why"], "call ended")

    def test_no_entry_past_the_stop(self):
        self.b.now = 89.0
        self.run_step()
        self.assertIsNone(self.b.position("X"))

    def test_flat_closes(self):
        self.run_step()
        self.now = entry("flat", n=3)
        self.run_step()
        self.assertIsNone(self.b.position("X"))

    def test_book_survives_restart(self):
        self.run_step()
        again = Fake(self.b.path)
        self.assertEqual(again.position("X")["call_id"], self.now["id"])


if __name__ == "__main__":
    unittest.main()
