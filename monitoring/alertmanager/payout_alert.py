#!/usr/bin/env python3
"""Raise an alert for every payout from the treasury that waits.

An approved payout runs seven days later at the earliest. Until then the validators
of its vote can cancel it. Run this every ten minutes, for example with cron. With an
Alertmanager it sends the alert there, else it prints the payouts for cron to mail.
A check that fails exits with an error, so it never looks like "nothing waits".
"""

from __future__ import annotations

import argparse
import base64
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TIMEOUT_SECONDS = 15
# An alert ends by itself when no run repeats it, and survives a few missed runs.
ALERT_LIFETIME = timedelta(hours=1)


def call(url: str, body: object = None) -> bytes:
    data = None if body is None else json.dumps(body).encode()
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read()


def query(rpc_url: str, path: str):
    answer = call(f"{rpc_url}/abci_query?{urlencode({'path': json.dumps(path)})}")
    response = json.loads(answer)["result"]["response"]
    if response.get("code", 0) != 0:
        raise RuntimeError(f"the node refused {path}: {response.get('log')}")
    return json.loads(base64.b64decode(response["value"]))


def payout_ids(rpc_url: str):
    after = ""
    while True:
        page = query(rpc_url, f"/keys/dao.payouts:/limit=200{after}")
        yield from page["items"]
        if not page["has_more"]:
            return
        after = f"/after={page['next_after']}"


def waiting_payouts(rpc_url: str) -> dict[str, dict]:
    payouts = {
        number: query(rpc_url, f"/get/dao.payouts:{number}") for number in payout_ids(rpc_url)
    }
    return {number: payout for number, payout in payouts.items() if payout["status"] == "waiting"}


def describe(number: str, payout: dict) -> str:
    amount = payout["amount"]
    if isinstance(amount, dict):
        [amount] = amount.values()
    return (
        f"Proposal {number} pays {amount} {payout['contract_name']} from the treasury to "
        f"{payout['to']}, not before {payout['payable_at'][:19]} UTC. If that is wrong, the "
        f"validators of the vote can stop it with dao.cancel_payout({number}) until it has run."
    )


def alert(chain: str, number: str, payout: dict) -> dict:
    now = datetime.now(UTC)
    return {
        "labels": {
            "alertname": "XianTreasuryPayoutWaiting",
            "severity": "warning",
            "profile": "shared_network",
            "chain": chain,
            "proposal_id": number,
        },
        "annotations": {
            "summary": "A payout from the treasury waits",
            "description": describe(number, payout),
        },
        # Alertmanager keeps the first start when a later run repeats the alert.
        "startsAt": now.isoformat(),
        "endsAt": (now + ALERT_LIFETIME).isoformat(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--rpc-url", required=True, help="RPC of your own node")
    parser.add_argument("--alertmanager-url", help="for example http://127.0.0.1:9093")
    args = parser.parse_args()
    payouts = waiting_payouts(args.rpc_url)
    if not args.alertmanager_url:
        for number, payout in payouts.items():
            print(describe(number, payout))
    elif payouts:
        chain = json.loads(call(f"{args.rpc_url}/status"))["result"]["node_info"]["network"]
        alerts = [alert(chain, number, payout) for number, payout in payouts.items()]
        call(f"{args.alertmanager_url}/api/v2/alerts", alerts)


if __name__ == "__main__":
    main()
