"""Select the local container CLI independently of the Docker release builder."""

from __future__ import annotations

import os
from collections.abc import Mapping


def container_runtime(env: Mapping[str, str] = os.environ) -> str:
    engine = env.get("XIAN_CONTAINER_RUNTIME", "docker")
    if engine not in ("docker", "podman"):
        raise ValueError("XIAN_CONTAINER_RUNTIME must be docker or podman")
    return engine


if __name__ == "__main__":
    try:
        print(container_runtime())
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
