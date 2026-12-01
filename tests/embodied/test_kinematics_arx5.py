# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); tests for the Zygos port.
"""Offline tests for the ARX-X5 kinematics port (no simulator, no network).

Target poses are TCP targets: target[:3, 3] is the desired grasp point (TCP),
not the link6 origin (they differ by TCP_OFFSET along the gripper x axis).
"""
from __future__ import annotations

import numpy as np
import pytest

from python.astra_embodied import kinematics_arx5 as kin

GOOD_Q = (0.0, 0.6, 0.8, 0.0, 0.6, 0.0)


def tcp_target(arm: str, q) -> np.ndarray:
    """The 4x4 target that asks solve()/line_path() to reproduce fk(q)'s TCP."""
    pose = kin.fk(arm, q)
    target = pose.copy()
    target[:3, 3] = kin.tcp(pose)
    return target


def test_fk_shape_and_base_proximity():
    for arm in kin.ARMS:
        pose = kin.fk(arm, [0.0] * 6)
        assert pose.shape == (4, 4)
        base = np.array(kin.BASES[arm][0])
        assert np.linalg.norm(pose[:3, 3] - base) < 1.0


def test_zero_pose_points_forward_horizontally():
    pose = kin.fk("left", [0.0] * 6)
    pitch, _, roll = kin.angles(pose[:3, :3])
    assert abs(pitch) < 1e-6
    assert roll == 0.0


def test_fk_rejects_bad_inputs():
    with pytest.raises(ValueError):
        kin.fk("middle", [0.0] * 6)
    with pytest.raises(ValueError):
        kin.fk("left", [0.0] * 5)


@pytest.mark.parametrize("pitch,yaw,roll", [(45.0, 30.0, -20.0), (0.0, 90.0, 45.0), (80.0, -120.0, 10.0)])
def test_orientation_angles_roundtrip(pitch, yaw, roll):
    p, y, r = kin.angles(kin.orientation(pitch, yaw, roll))
    assert abs(p - pitch) < 1e-6
    assert abs(kin._wrap(y - yaw)) < 1e-6
    assert abs(kin._wrap(r - roll)) < 1e-6


def test_vertical_pose_reports_roll_zero():
    p, _, r = kin.angles(kin.orientation(90.0, 30.0, 0.0))
    assert abs(p - 90.0) < 1e-6
    assert r == 0.0


def test_quaternion_roundtrip():
    rot = kin.orientation(30.0, 40.0, 50.0)
    assert np.allclose(kin.rot_from_quat(kin.quat_wxyz(rot)), rot, atol=1e-9)


def test_ik_solve_from_exact_seed_converges_immediately():
    for arm in kin.ARMS:
        res = kin.solve(arm, tcp_target(arm, GOOD_Q), GOOD_Q)
        assert res.ok
        assert res.pos_err_m == pytest.approx(0.0, abs=1e-9)


def test_ik_solve_reaches_tcp_target_from_perturbed_seed():
    for arm in kin.ARMS:
        target = tcp_target(arm, GOOD_Q)
        seed = [v + 0.08 for v in GOOD_Q]
        res = kin.solve(arm, target, seed)
        assert res.ok, f"{arm}: pos_err={res.pos_err_m} rot_err={res.rot_err_deg}"
        assert res.pos_err_m <= 0.002
        assert res.rot_err_deg <= 1.0


def test_best_solution_prefers_non_colliding():
    res = kin.best_solution("left", tcp_target("left", GOOD_Q), GOOD_Q)
    assert res.ok
    assert not res.collides


def test_line_path_vertical_lift():
    target = tcp_target("left", GOOD_Q)
    target[2, 3] += 0.05
    waypoints, reason = kin.line_path("left", GOOD_Q, target)
    assert reason is None, reason
    assert waypoints, "expected at least one waypoint"


def test_below_table_target_is_flagged():
    target = np.eye(4)
    target[:3, :3] = kin.orientation(90.0, 0.0, 0.0)
    target[:3, 3] = (0.0, 0.0, kin.TABLE_Z - 0.15)
    res = kin.best_solution("left", target, GOOD_Q)
    assert res.collides or not res.ok


def test_jacobian_shape():
    jac, end = kin.jacobian("left", GOOD_Q, offset=kin.TCP_OFFSET)
    assert jac.shape == (6, 6)
    assert end.shape == (4, 4)
