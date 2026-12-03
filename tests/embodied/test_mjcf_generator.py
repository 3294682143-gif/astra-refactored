"""Stage 2 offline tests for the programmatic MJCF generator (no mujoco needed).

The XML must be well formed and every kinematic constant must come from
kinematics_arx5 (single source of truth): joint origins/eulers/axes/ranges,
base poses and the TCP site offset.  The dynamic FK equivalence against real
MuJoCo is guarded separately in test_mujoco_backend.py (importorskip).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from python.astra_embodied import kinematics_arx5 as kin
from python.astra_embodied.mujoco_assets import (
    body_name_for,
    build_scene_assets,
    build_scene_xml,
)

OBJECTS = [
    {"object_id": "red", "color": "red", "xyz": (0.05, 0.10, 0.785)},
    {"object_id": "block 1", "color": "blue", "xyz": (-0.08, 0.02, 0.785)},
]
TARGETS = {"red": (0.0, 0.05, 0.785)}


def _body(root, name):
    for body in root.iter("body"):
        if body.get("name") == name:
            return body
    raise AssertionError(f"body {name!r} not found")


def test_scene_xml_well_formed_and_arms_match_kinematics():
    root = ET.fromstring(build_scene_xml("stack_blocks", OBJECTS, TARGETS))
    assert root.tag == "mujoco"
    assert root.find("compiler").get("angle") == "radian"
    for arm in kin.ARMS:
        (bx, by, bz), yaw = kin.BASES[arm]
        base = _body(root, f"{arm}_base")
        assert [float(v) for v in base.get("pos").split()] == [bx, by, bz]
        assert abs(float(base.get("euler").split()[2]) - yaw) < 1e-12
        for index, (pos, euler, axis) in enumerate(kin._CHAIN, start=1):
            body = _body(root, f"{arm}_link{index}")
            for got, want in zip((float(v) for v in body.get("pos").split()), pos):
                assert abs(got - want) < 1e-9
            for got, want in zip((float(v) for v in body.get("euler").split()), euler):
                assert abs(got - want) < 1e-9
            joint = body.find("joint")
            assert joint.get("name") == f"{arm}_joint{index}"
            assert [float(v) for v in joint.get("axis").split()] == list(axis)
            lo, hi = kin.JOINT_LIMITS[index - 1]
            got_lo, got_hi = (float(v) for v in joint.get("range").split())
            assert abs(got_lo - lo) < 1e-9 and abs(got_hi - hi) < 1e-9
        tcp = None
        for site in _body(root, f"{arm}_link6").iter("site"):
            if site.get("name") == f"{arm}_tcp":
                tcp = site
        assert tcp is not None
        assert abs(float(tcp.get("pos").split()[0]) - kin.TCP_OFFSET) < 1e-12
    # 6 joint servos + 2 finger servos per arm.
    positions = root.find("actuator").findall("position")
    assert len(positions) == 2 * (6 + 2)


def test_tabletop_and_cameras_and_markers():
    root = ET.fromstring(build_scene_xml("stack_blocks", OBJECTS, TARGETS))
    cameras = {cam.get("name") for cam in root.iter("camera")}
    assert {"cam_head", "cam_left_wrist", "cam_right_wrist", "cam_demo_iso"} <= cameras
    names = {geom.get("name") for geom in root.iter("geom")}
    assert "tabletop" in names and "floor" in names
    assert f"target_{body_name_for('red')}" in names
    table = next(g for g in root.iter("geom") if g.get("name") == "tabletop")
    assert abs(float(table.get("size").split()[0]) - 0.70) < 1e-9
    assert abs(float(table.get("size").split()[1]) - 0.55) < 1e-9


def test_objects_get_freejoint_and_sanitized_names():
    root = ET.fromstring(build_scene_xml("stack_blocks", OBJECTS, TARGETS))
    body = _body(root, body_name_for("block 1"))
    assert body.find("freejoint") is not None
    assert body_name_for("block 1") == "obj_block_1"
    geom = body.find("geom")
    assert geom.get("type") == "box"
    assert abs(float(geom.get("size").split()[0]) - 0.02) < 1e-9


def test_digit_assets_and_materials():
    objects = [{"object_id": "digit 3", "color": "gray", "xyz": (0.0, 0.0, 0.785), "digit": 3}]
    xml = build_scene_xml("solve_equation", objects, {"digit 3": (0.05, 0.0, 0.805)})
    assert 'material="mat_digit_3"' in xml
    assert 'file="digit_3.png"' in xml
    assets = build_scene_assets(objects)
    assert set(assets) == {"digit_3.png"}
    assert assets["digit_3.png"].startswith(b"\x89PNG")


def test_insert_peg_slot_builds_real_collision_frame():
    objects = [{"object_id": "peg", "kind": "peg", "color": "gray", "xyz": (0.0, 0.1, 0.80)}]
    root = ET.fromstring(build_scene_xml("insert_peg_slot", objects, {"peg": (0.05, 0.0, 0.805)}))
    walls = [g for g in root.iter("geom") if (g.get("name") or "").startswith("slot_wall")]
    assert len(walls) == 4
    for wall in walls:
        assert wall.get("contype") is None or wall.get("contype") != "0"  # real collision
    peg = _body(root, body_name_for("peg")).find("geom")
    assert peg.get("type") == "cylinder"


def test_all_six_task_families_generate():
    for family in ("stack_blocks", "align_blocks", "solve_equation",
                   "insert_peg_slot", "organize_table", "count_and_sort"):
        root = ET.fromstring(build_scene_xml(family, OBJECTS, TARGETS))
        assert root.tag == "mujoco"
        assert len(list(root.iter("body"))) >= 20
