"""Start the mainnet draft on this machine with throwaway accounts and check its launch shares.

Genesis is dated one year back, less a few minutes. The bonus stakes are locked
when the network starts and become free while it runs.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey
from localnet_accounts import new_account, send_twice
from malachite_localnet import (
    GENESIS,
    VALIDATOR_KEY,
    GenesisProfile,
    Localnet,
    start,
    stop,
)
from malachite_localnet_init import initialize, rpc_ports
from xian.genesis_builder import build_bundle_network_genesis
from xian.node_setup import write_json
from xian_py import XianAsync
from xian_py.account_master import account_backup_from_master, create_account_master
from xian_py.hybrid import HybridWallet

# The manifest checks of xian-configs read manifests with xian-cli.
sys.path.insert(0, str(Path(__file__).absolute().parents[2] / "xian-cli" / "src"))

BONUS = 500_000
YEAR = timedelta(days=365)
FEE_MONEY = 1_000  # for each account that sends transactions
CATCH_UP_SECONDS = 30
POLL_SECONDS = 0.1
REFUSED_CALL_CHI = 4_000  # a call that must fail cannot be simulated first
MEMBERS = ("first", "second", "lost", "spare")


def whole_path(text: str) -> Path:
    """The nodes run in folders of their own, so a relative path would miss there."""
    return Path(text).expanduser().absolute()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def load(path: Path):
    """A script of the copied xian-configs. It finds its files beside itself."""
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def consensus_key(node_home: Path) -> str:
    seed = bytes.fromhex((node_home / VALIDATOR_KEY).read_text())
    return MLDSA65PrivateKey.from_seed_bytes(seed).public_key().public_bytes_raw().hex()


def fund(bundle_path: Path, allocation_path: Path, accounts) -> None:
    """Give each account money for fees, out of the share of the DAO."""
    allocation = json.loads(allocation_path.read_text())
    balances = allocation["currency"]["balances"]
    balances |= dict.fromkeys(accounts, str(FEE_MONEY))
    balances["dao"] = str(int(balances["dao"]) - FEE_MONEY * len(accounts))
    write_json(allocation_path, allocation, overwrite=True)
    bundle = json.loads(bundle_path.read_text())
    [currency] = [row for row in bundle["contracts"] if row["name"] == "currency"]
    currency["constructor_args"]["initial_balances"] = balances
    write_json(bundle_path, bundle, overwrite=True)


def prepare(home: Path, configs: Path, ports: range, minutes: float) -> Localnet:
    """A local network whose genesis is the filled mainnet draft, checked like a final one."""
    manifest = json.loads((configs / "networks/mainnet/manifest.json").read_text())
    chain_id = manifest["chain_id"]
    initialize(home, chain_id, ports, configs, GenesisProfile.STRICT)
    network = Localnet.load(home)
    draft = home / "xian-configs"
    for folder in ("contracts", "networks", "scripts"):
        shutil.copytree(configs / folder, draft / folder)
    contracts = draft / "contracts"

    operators = [
        json.loads((network.node_home(node) / "operator-account.json").read_text())
        for node in network.nodes
    ]
    members = {name: create_account_master(chain_id, policy_version=2) for name in MEMBERS}
    write_json(home / "foundation-accounts.json", members, private=True)
    masters = [*operators, *members.values()]
    load(draft / "scripts/launch_people.py").fill(
        contracts,
        {
            "operators": [
                {"account": each["sender"], "consensus_key": consensus_key(network.node_home(node))}
                for each, node in zip(operators, network.nodes, strict=True)
            ],
            "foundation_members": [members[name]["sender"] for name in MEMBERS[:3]],
            "nameservice_manager": "con_foundation",
            "dex_owner": "con_foundation",
        },
        {each["sender"]: each["record"] for each in masters},
    )
    fund(
        contracts / "contracts_mainnet.json",
        contracts / "mainnet_allocations.json",
        [each["sender"] for each in masters],
    )
    genesis = build_bundle_network_genesis(
        chain_id=chain_id,
        network="mainnet",
        genesis_time=(datetime.now(UTC) - YEAR + timedelta(minutes=minutes)).isoformat(),
        runtime_features=manifest["runtime_features"],
        fee_policy=manifest["fee_policy"],
        contracts_dir=contracts,
    )
    checks = load(draft / "scripts/validate-manifests.py")
    checks.validate_contract_bundles()
    checks.validate_rendered_allocations(genesis)
    checks.validate_final_mainnet_genesis(genesis)
    write_json(home / GENESIS, genesis, overwrite=True)
    return network


async def reach(client: XianAsync, node, height: int) -> int:
    """Wait until a node has this block. Returns this height, or for 0 the one of the node."""
    deadline = time.monotonic() + CATCH_UP_SECONDS
    while (current := (await client.get_node_status()).latest_block_height) < height:
        require(time.monotonic() < deadline, f"{node.rpc_url} stays behind block {height}")
        await asyncio.sleep(POLL_SECONDS)
    return height or current


class Rehearsal:
    def __init__(self, network: Localnet):
        self.network = network
        self.operators = [
            json.loads((network.node_home(node) / "operator-account.json").read_text())
            for node in network.nodes
        ]
        self.members = json.loads((network.home / "foundation-accounts.json").read_text())
        self.clients = {}

    def client(self, master) -> XianAsync:
        name = master["sender"]
        if name not in self.clients:
            wallet = HybridWallet(account_backup_from_master(master, "active"), policy_version=2)
            self.clients[name] = XianAsync(self.network.nodes[0].rpc_url, wallet=wallet)
        return self.clients[name]

    async def close(self):
        for client in self.clients.values():
            await client.close()

    async def send(self, master, contract, function, *, refusal=None, **kwargs):
        chi = None if refusal is None else REFUSED_CALL_CHI
        reply = await self.client(master).send_tx(
            contract, function, kwargs, chi=chi, wait_for_tx=True, timeout_seconds=60
        )
        receipt = reply.receipt
        label = f"{contract}.{function}"
        require(receipt is not None, f"{label}: no receipt, {reply.message}")
        if refusal is None:
            require(receipt.success, f"{label} failed: {receipt.message}")
        else:
            require(
                not receipt.success and refusal in str(receipt.message),
                f"{label} should be refused with {refusal!r}: {receipt.message}",
            )
        return receipt

    async def state(self, contract, variable, *keys):
        """A value that is the same on every node, once all have the newest block of the first."""
        values, newest = [], 0
        for node in self.network.nodes:
            async with XianAsync(node.rpc_url) as client:
                newest = await reach(client, node, newest)
                values.append(await client.get_state(contract, variable, *keys))
        require(all(value == values[0] for value in values), f"{contract}.{variable}: {values}")
        return values[0]

    async def balance(self, account) -> Decimal:
        return Decimal(str(await self.state("currency", "balances", account) or 0))

    async def view(self, contract, function, **kwargs):
        return await self.client(self.operators[0]).call(contract, function, kwargs)

    async def stake(self, master) -> list[Decimal]:
        """The own stake of an active validator and the locked part of it."""
        record = await self.view("validators", "get_validator", account=master["sender"])
        require(record["active"], f"not active: {record}")
        return [Decimal(str(record[key])) for key in ("self_bond", "locked_bonus")]

    # -- the shares ------------------------------------------------------

    async def check_shares(self):
        count = len(self.operators)
        require(await self.balance("validators") == BONUS * count, "wrong escrow of the bonuses")
        require(await self.balance("con_foundation") == 1_000_000, "wrong foundation balance")
        for master in self.operators:
            require(await self.stake(master) == [BONUS, BONUS], "wrong stake at genesis")
        first = self.operators[0]
        await self.send(first, "validators", "unbond_self", amount=1, refusal="bonus stays staked")

    # -- the foundation --------------------------------------------------

    async def propose(self, member, *calls) -> int:
        actions = [
            {"contract": contract, "function": function, "kwargs": kwargs}
            for contract, function, kwargs in calls
        ]
        await self.send(member, "con_foundation", "propose", title="Rehearsal", calls=actions)
        return await self.state("con_foundation", "proposal_count")

    async def vote(self, member, number, **options):
        options = {"proposal_id": number, "choice": "for", **options}
        await self.send(member, "con_foundation", "vote", **options)

    async def execute(self, member, number, **options):
        await self.send(member, "con_foundation", "execute", proposal_id=number, **options)

    async def check_foundation(self):
        first, second, lost, spare = (self.members[name] for name in MEMBERS)
        account = new_account()
        payee = account.public_key
        pay = ("currency", "transfer", {"amount": 1000, "to": payee})
        number = await self.propose(first, pay)
        await self.vote(first, number)
        await self.execute(first, number, refusal="cannot be executed now")
        await self.vote(second, number)
        await self.execute(first, number)
        require(await self.balance(payee) == 1000, "two votes did not pay")

        number = await self.propose(
            first,
            ("con_dao_power", "set_seats", {"account": lost["sender"], "seats": 0}),
            ("con_dao_power", "set_seats", {"account": spare["sender"], "seats": 1}),
        )
        await self.vote(first, number)
        await self.vote(second, number)
        await self.execute(second, number)
        number = await self.propose(spare, pay)
        await self.vote(lost, number, refusal="no voting power")
        await self.vote(spare, number)
        await self.vote(first, number)
        await self.execute(spare, number)
        require(await self.balance(payee) == 2000, "the new member could not decide")
        await send_twice([node.rpc_url for node in self.network.nodes], account)

    # -- the validators --------------------------------------------------

    async def decide(self, kind, arg, voters):
        await self.send(voters[0], "validators", "propose_vote", type_of_vote=kind, arg=arg)
        number = await self.state("validators", "total_votes")
        for voter in voters[1:]:
            await self.send(voter, "validators", "vote", proposal_id=number, vote="yes")
        vote = await self.state("validators", "votes", number)
        require(vote["status"] == "approved", f"vote {number} is {vote}")

    async def check_fee_share(self):
        shares = [{"__fixed__": share} for share in ("0.5", "0", "0.2", "0.3")]
        voters = self.operators[: 4 if len(self.operators) > 3 else 1]
        await self.decide("reward_change", shares, voters)
        before = await self.balance("con_foundation")
        await self.send(voters[0], "currency", "transfer", amount=1, to="dao")
        require(await self.balance("con_foundation") > before, "no fee reached the foundation")

    async def remove(self, master, voters, *, to_dao, to_validator):
        """Vote a validator out and see where the bonus goes. Fees move a few XIAN too."""
        before = await self.balance("dao")
        await self.decide("remove_member", master["sender"], voters)
        gained = await self.balance("dao") - before
        require(to_dao <= gained < to_dao + 10, f"the DAO got {gained}, not {to_dao}")
        ids = await self.view("validators", "get_pending_unbond_ids", owner=master["sender"])
        amounts = [
            Decimal(str((await self.state("validators", "pending_unbonds", each))["amount"]))
            for each in ids
        ]
        require(sum(amounts) == to_validator, f"the validator gets {amounts}")

    async def check_year_end(self, ends: float):
        """Before the year a removed validator leaves the bonus to the DAO, later it keeps it."""
        removals = len(self.operators) > 4
        if removals:
            await self.remove(self.operators[4], self.operators[:4], to_dao=BONUS, to_validator=0)
        require(time.time() < ends, "the bonus year ended too early, use more minutes")
        await asyncio.sleep(ends - time.time() + 5)
        await self.send(self.operators[0], "currency", "transfer", amount=1, to="dao")
        for master in self.operators[: 4 if removals else None]:
            require(await self.stake(master) == [BONUS, 0], "a bonus is still locked")
        if removals:
            # Four validators are left. Four fifths of their votes are all of them.
            await self.remove(self.operators[3], self.operators[:4], to_dao=0, to_validator=BONUS)


async def check(network: Localnet, ends: float):
    rehearsal = Rehearsal(network)
    try:
        for step in ("check_shares", "check_foundation", "check_fee_share"):
            await getattr(rehearsal, step)()
            print(f"{step}: ok", flush=True)
        await rehearsal.check_year_end(ends)
        print("check_year_end: ok", flush=True)
    finally:
        await rehearsal.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("home", type=whole_path, help="a new folder for the network")
    parser.add_argument(
        "--configs", type=whole_path, required=True, help="checkout of xian-configs"
    )
    parser.add_argument("--app-bin", type=whole_path, required=True)
    parser.add_argument("--node-bin", type=whole_path, required=True)
    parser.add_argument("--validators", type=int, choices=(1, 4, 5), default=5)
    parser.add_argument("--port-offset", type=int, default=0)
    parser.add_argument("--year-ends-in", type=float, default=5, help="minutes from now")
    args = parser.parse_args()
    ports = rpc_ports(args.validators, args.port_offset)
    network = prepare(args.home, args.configs, ports, args.year_ends_in)
    genesis = json.loads((args.home / GENESIS).read_text())
    ends = datetime.fromisoformat(genesis["genesis_time"]).timestamp() + YEAR.total_seconds()
    try:
        start(network, app_bin=args.app_bin, node_bin=args.node_bin, timeout_seconds=90)
        asyncio.run(check(network, ends))
    finally:
        stop(network)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
