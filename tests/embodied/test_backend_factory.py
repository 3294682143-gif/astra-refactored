"""Stage 0: backend factory contract.

Default resolution stays Tier-1 CPU (zero behaviour change); an explicit
``mujoco`` request is fail-closed when the package is unavailable (never a
silent downgrade); ``auto`` honestly falls back to Tier-1 and tags the tier.
"""
from __future__ import annotations

import pytest

from python.astra_embodied import backend_factory
from python.astra_embodied.backend_factory import (
    BackendUnavailableError,
    create_backend,
    resolve_backend_kind,
)
from python.astra_embodied.sim_backend_cpu import CpuTabletopDualArmBackend


def test_default_and_env_resolution(monkeypatch):
    monkeypatch.delenv("ASTRA_EMBODIED_BACKEND", raising=False)
    assert resolve_backend_kind() == "cpu"
    monkeypatch.setenv("ASTRA_EMBODIED_BACKEND", "auto")
    assert resolve_backend_kind() == "auto"
    assert resolve_backend_kind("mujoco") == "mujoco"  # explicit beats env
    with pytest.raises(ValueError):
        resolve_backend_kind("pybullet")


def test_create_backend_cpu_is_default_and_tagged(monkeypatch):
    monkeypatch.delenv("ASTRA_EMBODIED_BACKEND", raising=False)
    backend = create_backend("stack_blocks", seed=0)
    assert isinstance(backend, CpuTabletopDualArmBackend)
    assert backend.backend_kind == "cpu"
    assert backend.backend_tier == "tier1_cpu"


def test_explicit_mujoco_unavailable_is_fail_closed(monkeypatch):
    def _missing():
        raise ImportError("No module named 'mujoco'")

    monkeypatch.setattr(backend_factory, "_load_mujoco_backend_class", _missing)
    with pytest.raises(BackendUnavailableError):
        create_backend("stack_blocks", seed=0, backend="mujoco")


def test_auto_falls_back_to_cpu_without_mujoco(monkeypatch):
    monkeypatch.setattr(backend_factory, "mujoco_available", lambda: False)
    backend = create_backend("stack_blocks", seed=0, backend="auto")
    assert isinstance(backend, CpuTabletopDualArmBackend)
    assert backend.backend_kind == "cpu"
    assert backend.backend_tier == "tier1_cpu"
