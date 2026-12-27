"""The check of a new account, against a node that breaks one promise at a time."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import localnet_accounts  # noqa: E402


class Node:
    """Answers like a strict node: it stores the keys that the first transfer carries."""

    def __init__(self, *, costs=(326, 326), known=None, stored=None, success=True):
        self.costs, self.record, self.stored, self.success = list(costs), known, stored, success
        self.sent = []

    def client(self, url, wallet=None):
        self.wallet = wallet or self.wallet
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def get_state(self, *key):
        assert key == ("_accounts", "records", self.wallet.public_key)
        return self.record

    async def send(self, amount, to, **_):
        self.sent.append((amount, to))
        self.record = self.stored or self.wallet.public_record
        receipt = SimpleNamespace(
            success=self.success, chi_used=self.costs.pop(0), message="refused by the test"
        )
        return SimpleNamespace(receipt=receipt, message=None)


@pytest.fixture(scope="module")
def account():
    return localnet_accounts.new_account()


def check(monkeypatch, account, node):
    monkeypatch.setattr(localnet_accounts, "XianAsync", node.client)
    monkeypatch.setattr(localnet_accounts, "CATCH_UP_SECONDS", 0.05)
    monkeypatch.setattr(localnet_accounts, "POLL_SECONDS", 0.01)
    return asyncio.run(localnet_accounts.send_twice(["first", "second"], account))


def test_a_new_account_sends_twice_for_the_same_price(monkeypatch, account):
    node = Node()
    assert check(monkeypatch, account, node) == 326
    assert node.sent == [(1, "dao")] * 2


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ({"costs": (4096, 326)}, "another price"),
        ({"known": {"epoch": 0}}, "before it sent anything"),
        ({"stored": {"epoch": 0}}, "other keys"),
        ({"success": False}, "refused by the test"),
    ],
)
def test_a_broken_promise_ends_the_run(monkeypatch, account, broken, reason):
    with pytest.raises(RuntimeError, match=reason):
        check(monkeypatch, account, Node(**broken))


def test_a_node_that_never_learns_the_keys_ends_the_run(monkeypatch, account):
    node = Node()
    monkeypatch.setattr(node, "get_state", AsyncMock(return_value=None))
    with pytest.raises(TimeoutError):
        check(monkeypatch, account, node)


def test_the_sponsor_pays_the_new_account(monkeypatch):
    twice, ledger = AsyncMock(return_value=326), AsyncMock()
    ledger.rpc = SimpleNamespace(urls=["first"])
    monkeypatch.setattr(localnet_accounts, "send_twice", twice)
    assert asyncio.run(localnet_accounts.check_new_account(ledger)) == 326
    urls, account = twice.await_args.args
    [call] = ledger.send.await_args.args
    assert urls == ["first"] and call["kwargs"] == {"to": account.public_key, "amount": 5}
