# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Programmatic MJCF assets for the Tier-2 MuJoCo backend (no private meshes)."""

from .arx5_dual_arm_mjcf import build_scene_assets, build_scene_xml, body_name_for

__all__ = ["body_name_for", "build_scene_assets", "build_scene_xml"]
