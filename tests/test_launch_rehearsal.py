"""The rehearsal network of the mainnet launch, without starting it."""

import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path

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
