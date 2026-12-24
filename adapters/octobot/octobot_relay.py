"""Send Signalview's verified, actionable calls to OctoBot as TradingView-style signals.

    python octobot_relay.py --url http://127.0.0.1:9000/webhook/trading_view --markets BTC ETH --token PIN

Thin wrapper around adapters/webhook/relay.py with --format octobot.
Past record only, not a forecast; paper-trade first.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "webhook"))
import relay  # noqa: E402

relay.SV_CLIENT = "octobot"

if __name__ == "__main__":
    relay.main(["--format", "octobot", "--state", "octobot_sent.json", *sys.argv[1:]])
