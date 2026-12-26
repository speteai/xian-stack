"""The local runtime is explicit and independent of the release builder."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import localnet_malachite_runtime as native
from validator_network import ValidatorNetwork


@pytest.mark.parametrize("runtime", [None, "docker", "podman"])
def test_local_runtime_lifecycle(runtime, tmp_path, monkeypatch):
    monkeypatch.delenv("XIAN_CONTAINER_RUNTIME", raising=False)
    if runtime:
        monkeypatch.setenv("XIAN_CONTAINER_RUNTIME", runtime)
    calls = []

    async def command(*args, **kwargs):
        calls.append(args)
        if "run" in args:
            args[args.index("--cidfile") + 1].write_text("db-id")

    def record(args, **kwargs):
        calls.append(tuple(args))
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(native, "command", command)
    monkeypatch.setattr(subprocess, "run", record)
    db = native.NativePostgres(tmp_path / "secret", "postgres:18.7")

    async def lifecycle():
        await db.start()
        await db.stop()
        await db.restart()
        await db.close()

    asyncio.run(lifecycle())
    net = ValidatorNetwork(tmp_path)
    net.restart(0)
    engine = runtime or "docker"
    assert [args[0] for args in calls] == [engine] * 7
    assert [args[1] for args in calls] == ["run", "exec", "stop", "start", "exec", "rm", "restart"]
    assert calls[-2][-1] == "db-id"
    assert calls[-1][-1] == net.container(0)


def test_invalid_runtime_never_invokes_an_executable(monkeypatch, tmp_path):
    monkeypatch.setenv("XIAN_CONTAINER_RUNTIME", "podmann")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected invocation"))
    with pytest.raises(ValueError, match="XIAN_CONTAINER_RUNTIME"):
        ValidatorNetwork(tmp_path).restart(0)


def test_database_mount_resolves_host_symlinks(tmp_path, monkeypatch):
    monkeypatch.setenv("XIAN_CONTAINER_RUNTIME", "podman")
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    db = native.NativePostgres(alias / "secret", "postgres:18.7")
    assert db.password_file == tmp_path.resolve() / "secret"


@pytest.mark.parametrize("engine,driver", [("docker", "local"), ("podman", "k8s-file")])
def test_intentkit_compose_selects_engine_and_logging(engine, driver, tmp_path, monkeypatch):
    import intentkit_backend

    (tmp_path / "docker-compose.yml").touch()
    (tmp_path / ".env.example").touch()
    env = {"XIAN_CONTAINER_RUNTIME": engine, "XIAN_INTENTKIT_DIR": str(tmp_path)}
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append((args, kw["env"])))
    intentkit_backend.run_intentkit_compose("ps", env=env)
    [(args, settings)] = calls
    assert args[:2] == [engine, "compose"]
    assert settings["XIAN_CONTAINER_LOG_DRIVER"] == driver
