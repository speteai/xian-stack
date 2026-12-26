"""The localnet Make targets drive the localnet scripts."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def dry_run(target, **environment):
    env = os.environ.copy()
    env.pop("XIAN_CONTAINER_RUNTIME", None)
    return subprocess.run(
        ["make", "--no-print-directory", "-n", target],
        cwd=ROOT,
        env=env | environment,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_localnet_defaults_use_the_native_backend():
    init = dry_run("localnet-init", LOCALNET_NODES="5", LOCALNET_GENESIS_PROFILE="strict")
    assert "malachite-localnet-init" in init
    assert "--nodes 5" in init
    assert '--genesis-profile "strict"' in init
    assert "malachite-localnet-start" in dry_run("localnet-up")
    assert "malachite-localnet-stop" in dry_run("localnet-down")
    assert "malachite-localnet-status" in dry_run("localnet-status")


def test_validator_image_uses_sibling_sources_and_a_separate_tag():
    build = dry_run("validator-build")
    assert "xian-abci=" in build and "xian-contracting=" in build
    assert "docker/xian-validator.Dockerfile" in build
    assert "xian-validator:local" in build and "xian-node-malachite" not in build
    assert "integrated-malachite" in dry_run("abci-build")
    gate = dry_run("validator-e2e")
    assert "validator_manifest.py build" in gate
    assert "validator_rehearsal.py" in gate and "prepare-matrict-localnet" in gate


def test_graphql_rehearsal_builds_the_image_it_tests():
    recipe = dry_run("graphql-rehearsal", LOCALNET_E2E_NODE_BIN="/qualified/node")
    build, run = recipe.index("docker build"), recipe.index("rehearse-graphql.py")
    assert build < run
    assert recipe.count("xian-postgraphile:rehearsal") == 2
    assert '--malachite-node-bin "/qualified/node"' in recipe[run:]


def test_podman_uses_existing_validator_image_without_changing_builds():
    options = dict(XIAN_CONTAINER_RUNTIME="podman", VALIDATOR_IMAGE="localhost/custom:v1")
    for target in ("validator-e2e", "validator-operator"):
        run = dry_run(target, **options)
        assert "validator_manifest.py build" not in run
        assert '--image "localhost/custom:v1"' in run
    assert "docker buildx build" in dry_run("abci-build", **options)
    assert "validator_manifest.py build" in dry_run("validator-build", **options)
    assert "podman build" in dry_run("graphql-rehearsal", **options)


def test_podman_compose_targets():
    for target, service in (
        ("dev-contracting-down", "contracting"),
        ("monitoring-down", "monitoring"),
    ):
        recipe = dry_run(target, XIAN_CONTAINER_RUNTIME="podman")
        assert "podman compose" in recipe
        assert f"-f docker-compose-{service}.yml down" in recipe


def test_podman_cannot_silently_skip_validator_build_checks():
    for setting in ("VALIDATOR_STRICT=1", "VALIDATOR_MANIFEST=approved.json"):
        result = subprocess.run(
            ["make", "-n", "validator-e2e", "XIAN_CONTAINER_RUNTIME=podman", setting],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "requires Docker" in result.stderr
