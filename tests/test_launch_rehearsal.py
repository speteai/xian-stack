"""The rehearsal network of the mainnet launch, without starting it."""

import asyncio
import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CONFIGS = SCRIPTS.parents[1] / "xian-configs"
sys.path.insert(0, str(SCRIPTS))
import launch_rehearsal  # noqa: E402
from malachite_localnet import GENESIS  # noqa: E402
from xian_runtime_types.numeric_wire import decode_wire_numbers  # noqa: E402


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    home = tmp_path_factory.mktemp("launch") / "home"
    before = {path.name: path.read_bytes() for path in (CONFIGS / "contracts").glob("*.json")}
    network = launch_rehearsal.prepare(home, CONFIGS, range(43900, 43915, 3), 5)
    assert before == {
        path.name: path.read_bytes() for path in (CONFIGS / "contracts").glob("*.json")
    }
    genesis = json.loads((home / GENESIS).read_text())
    rows = genesis["abci_genesis"]["genesis"]
    yield network, {row["key"]: decode_wire_numbers(row["value"]) for row in rows}
    shutil.rmtree(home)


def test_five_validators_start_with_a_bonus(prepared):
    network, state = prepared
    accounts = [each["sender"] for each in launch_rehearsal.Rehearsal(network).operators]
    assert state["validators.active_validators"] == accounts
    assert {state[f"validators.bonus_stake:{name}"] for name in accounts} == {500_000}
    assert state["currency.balances:validators"] == 2_500_000


def test_everybody_can_pay_fees_and_the_supply_stays_the_same(prepared):
    network, state = prepared
    rehearsal = launch_rehearsal.Rehearsal(network)
    for master in (*rehearsal.operators, *rehearsal.members.values()):
        assert state[f"currency.balances:{master['sender']}"] == 1000
        assert state[f"_accounts.records:{master['sender']}"] == master["record"]
    held = [value for key, value in state.items() if key.startswith("currency.balances:")]
    assert sum(Decimal(str(value)) for value in held) == 111_111_111


def test_private_keys_are_not_readable_by_others(prepared):
    network, _ = prepared
    assert (network.home / "foundation-accounts.json").stat().st_mode & 0o077 == 0


def test_relative_paths_name_the_same_files_in_the_folder_of_a_node(tmp_path, monkeypatch):
    """The nodes run in folders of their own, so they need whole paths."""
    monkeypatch.chdir(tmp_path)
    given = {}

    def prepare(home, configs, *_):
        given.update(home=home, configs=configs)
        (tmp_path / "net").mkdir()
        (tmp_path / "net" / GENESIS).write_text('{"genesis_time": "2026-01-01T00:00:00+00:00"}')

    async def check(*_):
        return None

    monkeypatch.setattr(launch_rehearsal, "prepare", prepare)
    monkeypatch.setattr(launch_rehearsal, "check", check)
    monkeypatch.setattr(launch_rehearsal, "stop", lambda _: None)
    monkeypatch.setattr(launch_rehearsal, "start", lambda _, **options: given.update(options))
    paths = ["net", "--configs", "configs", "--app-bin", "bin/app", "--node-bin", "bin/node"]
    monkeypatch.setattr(sys, "argv", ["launch_rehearsal.py", *paths])

    assert launch_rehearsal.main() == 0

    assert given["home"] == tmp_path / "net"
    assert given["configs"] == tmp_path / "configs"
    assert given["app_bin"] == tmp_path / "bin/app"
    assert given["node_bin"] == tmp_path / "bin/node"


class FakeNode:
    """A node one block behind the first one. It catches up at the second question."""

    def __init__(self, heights, values):
        self.heights, self.values = heights, values

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def get_node_status(self):
        if len(self.heights) > 1:
            self.heights.pop(0)
        return SimpleNamespace(latest_block_height=self.heights[0])

    async def get_state(self, *_):
        return self.values[self.heights[0]]


def read(monkeypatch, behind):
    nodes = {"first": FakeNode([301], {301: 3}), "second": behind}
    monkeypatch.setattr(launch_rehearsal, "XianAsync", nodes.__getitem__)
    monkeypatch.setattr(launch_rehearsal, "POLL_SECONDS", 0, raising=False)
    rehearsal = object.__new__(launch_rehearsal.Rehearsal)
    rehearsal.network = SimpleNamespace(nodes=[SimpleNamespace(rpc_url=name) for name in nodes])
    return asyncio.run(rehearsal.state("validators", "total_votes"))


def test_a_node_that_is_one_block_behind_is_waited_for(monkeypatch):
    assert read(monkeypatch, FakeNode([300, 300, 301], {300: 2, 301: 3})) == 3


def test_another_value_at_the_same_height_is_an_error(monkeypatch):
    with pytest.raises(RuntimeError, match=r"total_votes: \[3, 2\]"):
        read(monkeypatch, FakeNode([301], {301: 2}))


def test_a_node_that_stays_behind_is_an_error(monkeypatch):
    monkeypatch.setattr(launch_rehearsal, "CATCH_UP_SECONDS", 0.05, raising=False)
    with pytest.raises(RuntimeError, match="second stays behind block 301"):
        read(monkeypatch, FakeNode([300], {300: 3}))
