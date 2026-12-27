"""Live checks of a treasury payout: it waits seven days, and its voters can cancel it.

The payment itself needs a clock that is seven days ahead, so this phase leaves one
payout waiting. The later phases carry it through restarts, catch-up and replay.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from datetime import datetime, timedelta

from localnet_chain_checks import agreement, query, require, wallet
from localnet_contract_suite import matching_receipts
from localnet_e2e_support import finalized_receipt, normalize_value

PAYOUT_WAIT = timedelta(days=7)
PAYOUT_AMOUNT = 1_000
# Enough for each call, also for one that fails or that completes a cancellation.
PAYOUT_CALL_CHI = 2_000
RETRY_SECONDS = 0.5


async def payout_phase(runner, session):
    outsider = wallet(runner, "payout-outsider")
    voters = runner.governance_wallets_for_funding(5)
    await runner.fund_wallets(session, [*voters, outsider], amount=5_000)
    async with AsyncExitStack() as stack:
        members = [
            await stack.enter_async_context(runner.client(voter, index, session))
            for index, voter in enumerate(voters)
        ]
        stranger = await stack.enter_async_context(runner.client(outsider, 0, session))
        return await check_payouts(runner, session, members, stranger)


async def check_payouts(runner, session, members, stranger):
    recipient = wallet(runner, "payout-recipient").public_key
    held = await everywhere(runner, session, "currency.balances:dao")

    async def state_of(number, status):
        await agreement(session, runner.nodes)
        payout = await everywhere(runner, session, f"dao.payouts:{number}")
        require(payout["status"] == status, f"payout {number} is {payout}, expected {status}")
        now_held = await everywhere(runner, session, "currency.balances:dao")
        require(now_held == held, f"the treasury balance moved from {held} to {now_held}")
        return payout

    async def call(sender, function, number, label, refusal=None):
        submission = await sender.send_tx(
            "dao", function, {"proposal_id": number}, chi=PAYOUT_CALL_CHI, wait_for_tx=True
        )
        receipt = finalized_receipt(submission)
        require(receipt is not None, f"{label}: no receipt")
        expected = receipt.success if refusal is None else refusal in str(receipt.message)
        require(
            expected and receipt.success is (refusal is None),
            f"{label}: success={receipt.success}, message={receipt.message!r}",
        )
        await matching_receipts(runner, session, submission, success=refusal is None)

    async def approve(label):
        # Four of five equal votes decide, so the last member has not voted.
        vote = await runner.approve_members_vote(
            members[0],
            [(f"node{index}", member) for index, member in enumerate(members[1:4], 1)],
            type_of_vote="dao_payout",
            arg={"contract_name": "currency", "amount": PAYOUT_AMOUNT, "to": recipient},
            label_prefix=label,
        )
        number = vote["proposal_id"]
        payout = await state_of(number, "waiting")
        opened = datetime.fromisoformat(str(vote["proposal_final"]["created_at"]))
        wait = datetime.fromisoformat(str(payout["payable_at"])) - opened
        require(
            PAYOUT_WAIT <= wait < PAYOUT_WAIT + timedelta(hours=1),
            f"payout {number} waits {wait}, not seven days",
        )
        return number

    first = await approve("payout-to-cancel")
    await call(stranger, "pay", first, "early payment", "seven days after")
    await call(stranger, "cancel_payout", first, "cancellation by an outsider", "Only validators")
    await call(members[1], "cancel_payout", first, "first cancellation")
    await state_of(first, "waiting")
    await call(members[1], "cancel_payout", first, "second cancellation", "Already cancelled")
    await call(members[4], "cancel_payout", first, "deciding cancellation")
    cancelled = await state_of(first, "cancelled")
    await call(stranger, "pay", first, "payment after the cancellation", "No waiting payout")

    second = await approve("payout-to-keep")
    expected = {str(first): ["waiting", "cancelled"], str(second): ["waiting"]}
    return {
        "cancelled": normalize_value(cancelled),
        "waiting": normalize_value(await state_of(second, "waiting")),
        "events": await indexed_payouts(runner, session, expected),
    }


async def everywhere(runner, session, key):
    """The value of a key, which must be the same on every node."""
    values = [await query(session, node, f"/get/{key}") for node in runner.nodes]
    for node, value in zip(runner.nodes, values, strict=True):
        require(value == values[0], f"{node.moniker} has {key}={value}, not {values[0]}")
    return values[0]


async def indexed_payouts(runner, session, expected):
    """The statuses the index reports for each payout, oldest first."""
    if runner.bds_node is None:
        return None
    deadline = time.monotonic() + runner.args.rpc_timeout_seconds
    while True:
        events = await query(session, runner.bds_node, "/events/dao/TreasuryPayout/limit=100")
        found = {}
        for event in sorted(events, key=lambda event: event["id"]):
            fields = json.loads(event["data_indexed"])
            found.setdefault(str(fields["proposal_id"]), []).append(fields["status"])
        if found == expected:
            return found
        require(time.monotonic() < deadline, f"the index has {found}, expected {expected}")
        await asyncio.sleep(RETRY_SECONDS)
