"""The payout phase against a chain that keeps the rules, and against ones that break one."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import localnet_payout_checks as checks
from localnet_e2e_support import E2EError

NOW = datetime(2027, 1, 1, 12)


class Chain:
    """The payouts of the `dao` contract with five equal voters. ``fault`` breaks one rule."""

    def __init__(self, fault=None):
        self.fault = fault
        self.balances = {"dao": 100_000}
        self.payouts, self.cancelled, self.events = {}, {}, []
        self.nodes = [SimpleNamespace(moniker=f"node-{i}") for i in range(5)]
        self.bds_node = self.nodes[0]
        self.validator_wallets = [SimpleNamespace(public_key=f"validator-{i}") for i in range(5)]
        self.args = SimpleNamespace(rpc_timeout_seconds=0.05)
        self.index_lag = 0

    def governance_wallets_for_funding(self, count):
        return self.validator_wallets[:count]

    async def fund_wallets(self, _session, wallets, *, amount):
        self.funded = [wallet.public_key for wallet in wallets]

    @asynccontextmanager
    async def client(self, wallet, _node, _session):
        yield SimpleNamespace(
            name=wallet.public_key,
            send_tx=lambda contract, function, kwargs, **_: self.send(
                wallet.public_key, contract, function, kwargs["proposal_id"]
            ),
        )

    def record(self, number, status):
        self.payouts[number]["status"] = status
        if not (self.fault == "no event" and status == "cancelled"):
            self.events.append({"proposal_id": number, "status": status})

    async def approve_members_vote(self, proposer, voters, *, type_of_vote, arg, label_prefix):
        assert type_of_vote == "dao_payout"
        assert len({proposer.name, *(voter.name for _name, voter in voters)}) == 4
        number = len(self.payouts) + 1
        wait = timedelta(days=6 if self.fault == "shorter wait" else 7)
        self.payouts[number] = {**arg, "payable_at": str(NOW + timedelta(seconds=9) + wait)}
        self.record(number, "waiting")
        if self.fault == "paid at once":
            self.balances["dao"] -= arg["amount"]
        return {"proposal_id": number, "proposal_final": {"created_at": str(NOW)}}

    async def send(self, sender, contract, function, number):
        assert contract == "dao"
        problem = getattr(self, function)(sender, number)
        receipt = SimpleNamespace(success=problem is None, message=problem, execution={})
        return SimpleNamespace(finalized=True, receipt=receipt, tx_hash="AA")

    def pay(self, _sender, number):
        if self.fault == "pay is broken":
            return "KeyError"
        if self.payouts[number]["status"] != "waiting" and self.fault != "paid after cancelling":
            return "No waiting payout."
        if self.fault == "paid too early" or self.payouts[number]["status"] == "cancelled":
            return None
        return "A payout runs seven days after its approval."

    def cancel_payout(self, sender, number):
        voters = self.cancelled.setdefault(number, [])
        if not sender.startswith("validator") and self.fault != "outsider cancels":
            return "Only validators of the vote can cancel."
        if self.payouts[number]["status"] != "waiting":
            return "No waiting payout."
        if sender in voters and self.fault != "counted twice":
            return "Already cancelled by you."
        voters.append(sender)
        if len(voters) == (1 if self.fault == "one is enough" else 2):
            self.record(number, "cancelled")
        return None

    async def query(self, _session, node, path):
        if path.startswith("/events/dao/TreasuryPayout/"):
            self.index_lag -= 1
            if self.index_lag >= 0:
                return []
            # The index answers with the newest event first.
            return [
                {"id": index, "data_indexed": json.dumps(event), "data": json.dumps({"amount": 1})}
                for index, event in enumerate(self.events)
            ][::-1]
        key = path.removeprefix("/get/")
        if key == "currency.balances:dao":
            return self.balances["dao"]
        payout = dict(self.payouts[int(key.removeprefix("dao.payouts:"))])
        if self.fault == "nodes differ" and node is self.nodes[3]:
            payout["status"] = "paid"
        return payout


def run(monkeypatch, fault=None, index_lag=0):
    chain = Chain(fault)
    if index_lag:
        chain.index_lag, chain.args.rpc_timeout_seconds = index_lag, 20

    async def settled(*_args, **_kwargs):
        return None

    monkeypatch.setattr(checks, "query", chain.query)
    monkeypatch.setattr(checks, "agreement", settled)
    monkeypatch.setattr(checks, "matching_receipts", settled)
    monkeypatch.setattr(
        checks, "wallet", lambda _runner, label: SimpleNamespace(public_key=f"{label}-address")
    )
    return chain, asyncio.run(checks.payout_phase(chain, object()))


def test_one_payout_is_cancelled_and_one_keeps_waiting_for_the_later_phases(monkeypatch):
    chain, result = run(monkeypatch)
    assert [payout["status"] for payout in chain.payouts.values()] == ["cancelled", "waiting"]
    assert result["cancelled"]["status"] == "cancelled"
    assert result["waiting"]["status"] == "waiting"
    assert result["events"] == {"1": ["waiting", "cancelled"], "2": ["waiting"]}
    # A validator who voted for the payout and one who did not vote.
    assert chain.cancelled == {1: ["validator-1", "validator-4"]}
    # Whoever sends a call needs XIAN for its fee.
    assert set(chain.funded) >= {f"validator-{i}" for i in range(5)} | {"payout-outsider-address"}


def test_a_network_without_an_index_is_checked_by_its_state(monkeypatch):
    monkeypatch.setattr(
        Chain, "bds_node", property(lambda self: None, lambda self, _: None), raising=False
    )
    _chain, result = run(monkeypatch)
    assert result["events"] is None


def test_the_index_may_lag_behind_the_chain(monkeypatch):
    monkeypatch.setattr(checks, "RETRY_SECONDS", 0)
    _chain, result = run(monkeypatch, index_lag=2)
    assert result["events"]["1"] == ["waiting", "cancelled"]


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("paid at once", "treasury balance"),
        ("shorter wait", "seven days"),
        ("paid too early", "early payment"),
        ("pay is broken", "early payment"),
        ("outsider cancels", "cancellation by an outsider"),
        ("one is enough", "waiting"),
        ("counted twice", "second cancellation"),
        ("paid after cancelling", "payment after the cancellation"),
        ("nodes differ", "node-3"),
        ("no event", "index"),
    ],
)
def test_a_chain_that_breaks_a_rule_fails_the_phase(monkeypatch, fault, message):
    with pytest.raises(E2EError, match=message):
        run(monkeypatch, fault)
