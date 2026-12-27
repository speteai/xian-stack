"""Prove on a strict network that a new account is free: it receives and sends at once."""

from __future__ import annotations

import asyncio

from xian_py import XianAsync
from xian_py.account import AccountWallet
from xian_py.wallet import HDWallet

CATCH_UP_SECONDS = 30
POLL_SECONDS = 0.1


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def new_account() -> AccountWallet:
    return AccountWallet.from_mnemonic(HDWallet().mnemonic_str)


async def send_twice(urls: list[str], account: AccountWallet, recipient: str = "dao") -> int:
    """``account`` was paid and never sent anything. Returns the chi of each of its transfers."""
    address, costs = account.public_key, []
    async with XianAsync(urls[0], wallet=account) as client:
        known = await read_keys(client, account)
        require(known is None, f"the network knows {address} before it sent anything")
        for _ in range(2):
            reply = await client.send(1, recipient, wait_for_tx=True, timeout_seconds=60)
            require(reply.receipt is not None, f"no receipt for a new account: {reply.message}")
            require(reply.receipt.success, f"a new account cannot send: {reply.receipt.message}")
            costs.append(reply.receipt.chi_used)
    require(costs[0] == costs[1], f"the first transaction has another price: {costs}")
    await asyncio.gather(*(wait_for_keys(url, account) for url in urls))
    return costs[0]


async def wait_for_keys(url: str, account: AccountWallet) -> None:
    async with XianAsync(url) as client, asyncio.timeout(CATCH_UP_SECONDS):
        while (known := await read_keys(client, account)) is None:
            await asyncio.sleep(POLL_SECONDS)
    require(known == account.public_record, f"{url} has other keys of {account.public_key}")


async def read_keys(client: XianAsync, account: AccountWallet) -> dict | None:
    return await client.get_state("_accounts", "records", account.public_key)


async def check_new_account(ledger) -> int:
    """Pay a new account from the sponsor of ``ledger``, then let it send."""
    account = new_account()
    kwargs = {"to": account.public_key, "amount": 5}
    await ledger.send({"contract": "currency", "function": "transfer", "kwargs": kwargs})
    return await send_twice(ledger.rpc.urls, account)
