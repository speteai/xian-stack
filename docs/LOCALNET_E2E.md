# Localnet End-to-End Suites

`make localnet-e2e` runs the five-validator suites from the
[README](../README.md#end-to-end-validation). This page has the details for
people who run, extend or schedule them.

## Suites

The core and full suites require Node.js and the sibling wallet build. The full
suite also uses the sibling contract catalog, DEX and automation service. It
runs a transfer-only chain with short evidence windows to test live pruning,
archival reads and restart, on the port range of the private payment network
after that network stops.

Full runs each of the 13 core phases once in the same relative order, with
additional checks between them. Register new core phases in
`scripts/localnet_e2e_phases.py` and select them from the full registry.

### Treasury payout

The `12-treasury-payout` phase approves two payouts from the treasury. It checks that the
money stays for seven days, that nobody can start a payout earlier, that one validator
can't cancel it and two of five can. The second payout keeps waiting, so the restart,
catch-up and replay phases carry it along. The suite does not move the clock, so it never
sees the payment itself.

### Shares at launch

`scripts/launch_rehearsal.py` is a run of its own. It fills the mainnet draft of
`xian-configs` with throwaway accounts, checks it like a final genesis, and dates it one
year back less a few minutes, so that the bonus year ends while the network runs:

```bash
../xian-cli/.venv/bin/python scripts/launch_rehearsal.py /tmp/launch-rehearsal \
  --configs ../xian-configs \
  --app-bin ../xian-abci/.venv/bin/xian-abci \
  --node-bin ../xian-abci/malachite-node/target/release/xian-malachite
```

It checks, with the same values on every node:

- each of the five validators has 500,000 XIAN of own stake and can't take it out
- `con_foundation` pays with two votes and not with one, and replaces a lost member
- the paid account is new: it sends twice for the same price, and every node then has its
  keys
- a fee share for the foundation arrives at `con_foundation`
- a validator removed before the date leaves its bonus to the DAO, one removed after
  the date gets it back as an unbond

`--validators 1` runs everything but the removals. The network stops at the end.
Delete its folder afterwards, it holds the private keys.

### Replay with the native application

The validators of these suites run the Python application, the validator image
runs the native one. The full suite therefore syncs one more observer from the
first block with `xian-replay`. Every header commits the state and the results
of the block before it, so the observer stops at the first block on which the
two applications disagree.

### Governed protocol upgrade

The full suite ends with a governed protocol upgrade; the upgrade suite runs
only that phase. It builds a second application environment whose vm-core has
the `test-protocols` cargo feature, in `.artifacts` with its own uv cache so the
test wheel never reaches release environments. Pass
`LOCALNET_E2E_TEST_PROTOCOL_APP_BIN` to reuse one.

On a disposable chain with a 20-block minimum lead and a 5-block cancel cutoff,
four validators run the test build and one runs the release build. Governance
schedules the test protocol, cancels it before the cutoff, schedules it again
and has a late cancel refused. The release validator must exit with code 86
after the height before activation and refuse to restart. The others cross, where
the same transfer costs one more chi. The stopped validator then restarts on the
test build and catches up. Release images refuse a vm-core with test protocols
(`scripts/release_protocols.py`).

## Ports, binaries and evidence

E2E defaults to ports 27000–27032 (offset `-10000` from 37000). For concurrent
runs, set `LOCALNET_E2E_PORT_OFFSET` to give each network its own range outside
the host's dynamic TCP ports.

Use existing locally built executables with
`LOCALNET_E2E_NODE_BIN=/absolute/path/to/xian-malachite` and
`LOCALNET_E2E_NATIVE_APP_BIN=/absolute/path/to/xian-replay`.
`LOCALNET_E2E_BUILD=0` builds nothing, so the full and upgrade suites then need
`LOCALNET_E2E_TEST_PROTOCOL_APP_BIN`. Both Cargo and the harness honor
`CARGO_TARGET_DIR` relative to this checkout.

Evidence is left under `.artifacts/localnet-e2e`. Only the sanitized public proof
is suitable for CI publication.

## When CI runs them

- **Validate** runs smoke checks on branch pushes, pull requests and manual runs.
- **Localnet Safety** runs core on pull requests targeting `main`, and full on
  every push to `main` and daily at 02:17 UTC. A manual run in Actions can select
  core, full or upgrade and defaults to full. Local runs default to core.
- **Release** tags matching `v*` require full qualification before publication.
- **Validator Rehearsal** builds the validator image from the release-manifest
  pins and runs `make validator-e2e` on every push to `main`, on `v*` tags and on
  manual runs, reusing image layers from the Actions cache.

## Peer isolation and key rotation

Use a locally built native image with the current transport and application.

```bash
make abci-build
XIAN_REHEARSAL_IMAGE=xian-node-malachite:local \
  uv run --locked pytest -q -s tests/test_malachite_isolation.py
```

The test launches four strict validators with independent stores and peer
credentials on an internal Docker bridge. It publishes no ports. It checks
certified block and application hash agreement before and after a validator
outage. It then changes one transport key, checks that the unenrolled node cannot
follow the other three, updates the trusted rosters, and confirms that all four
converge again. Cleanup removes only the rehearsal containers, anonymous volumes
and bridge. Use separate machines for independent clock, network, storage and
host failure testing.

## Public GraphQL

To qualify public indexed reads, run the
[GraphQL proxy rehearsal](../docker/README.md#public-graphql) separately from
other five-validator runs.
