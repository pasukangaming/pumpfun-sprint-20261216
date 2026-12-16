# SPDX-License-Identifier: MIT
"""Smoke tests: the bot speaks agent-fun/replay/v2 and stays flat on a
brand-new coin with no proven demand. Stdlib unittest only."""

import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))

import main  # noqa: E402
import makefun_bot  # noqa: E402

SOL = 1_000_000_000
MINT = "FdfDYUcHRar4ezebmC7dbYvFLjoFK7ceUy5WzHzvpump"


def hello():
    return {
        "type": "hello", "protocol": makefun_bot.PROTOCOL, "seed": "42",
        "capital": {"lamports": str(10 * SOL)},
        "caps": {"max_open_positions": 5, "max_order_bps_of_real_reserve": 100,
                 "max_orders_per_batch": 16, "shorts": False, "leverage": False},
        "latency_slots": 2,
        "fees": {"protocol_bps_fallback": 95, "creator_bps_fallback": 30,
                 "base_fee_lamports": "5000", "priority_fee_lamports": "100000",
                 "failed_tx_bps": 200},
    }


class SmokeTest(unittest.TestCase):
    def test_flat_on_new_coin_and_replies_per_batch(self):
        acct = {"cash_lamports": str(10 * SOL), "positions": []}
        create = {
            "event": "CreateEvent", "mint": MINT, "slot": 100,
            "creator": "E1CrPhVtP9A7XWyAZQacdG5LxZSENRDm2FVrmV3Ndz1Y",
            "virtual_token_reserves": "1073000000000000",
            "virtual_quote_reserves": "30000000000",
            "real_token_reserves": "793100000000000",
        }
        messages = [
            hello(),
            {"type": "batch", "seq": 0, "slot": 100, "events": [create],
             "marks": [], "fills": [], "account": acct},
            {"type": "batch", "seq": 1, "slot": 101, "events": [],
             "marks": [], "fills": [], "account": acct},
            {"type": "done", "seq": 2, "reason": "end_of_data", "account": acct},
        ]
        src = io.BytesIO(("\n".join(json.dumps(m) for m in messages) + "\n").encode())
        out = io.StringIO()
        result = makefun_bot.run(main.on_batch, input=src, output=out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(result.batches, 2)
        self.assertEqual([r["seq"] for r in replies], [0, 1])
        self.assertTrue(all(r["orders"] == [] for r in replies))


if __name__ == "__main__":
    unittest.main()
