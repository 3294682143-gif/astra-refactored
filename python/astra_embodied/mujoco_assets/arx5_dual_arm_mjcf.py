# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Programmatic MJCF generator for the ARX-X5 dual-arm tabletop (Tier-2).

Every kinematic constant is read from :mod:`kinematics_arx5` (single source of
truth): base poses, the six joint origins/eulers/axes, joint limits and the TCP
offset — nothing is hand-copied.  The generated model therefore reproduces
``kin.fk`` / ``kin.tcp`` to sub-millimetre precision (guarded offline by
tests/embodied/test_mjcf_generator.py and, with mujoco installed, by
tests/embodied/test_mujoco_backend.py).

Scene contents: industrial workbench with a checker PBR tabletop, three-point
lighting with real shadows, four cameras (head / two wrist / demo iso), target
marker rings (visual only, no collision), freejoint rigid bodies for all six
task families and the four-wall slot frame for insert_peg_slot.
"""
from __future__ import annotations

import io
import re

from .. import kinematics_arx5 as kin
from ..sim_backend_cpu import COLORS

TABLE_THICKNESS = 0.04
FINGER_TRAVEL = 0.045
BLOCK_MASS = 0.06
CAMERAS = ("cam_head", "cam_left_wrist", "cam_right_wrist", "cam_demo_iso")


def _fmt(values) -> str:
    # repr() gives the shortest round-trip-exact float literal: the MJCF chain
    # stays bit-identical to kinematics_arx5 (no .10g truncation of base yaw).
    return " ".join(repr(float(v)) for v in values)


def _rgba(color: str) -> str:
    rgb = COLORS.get(color, (200, 200, 200))
    return " ".join(f"{channel / 255:.4f}" for channel in rgb) + " 1"


def body_name_for(object_id: str) -> str:
    """MJCF-safe body name for a scene object id (ids may contain spaces)."""
    return "obj_" + re.sub(r"[^A-Za-z0-9_]", "_", object_id)


def _arm_xml(arm: str) -> str:
    (bx, by, bz), yaw = kin.BASES[arm]
    ring = "0.15 0.65 0.95 1" if arm == "left" else "0.75 0.78 0.82 1"
    out = [
        f'<body name="{arm}_base" pos="{_fmt((bx, by, bz))}" euler="0 0 {yaw!r}">',
        f'<geom name="{arm}_base_shell" type="cylinder" size="0.055 0.028" '
        f'pos="0 0 0.012" rgba="0.16 0.17 0.19 1"/>',
    ]
    for index, (pos, euler, axis) in enumerate(kin._CHAIN, start=1):
        lo, hi = kin.JOINT_LIMITS[index - 1]
        # link6 decor shell must stop well short of the TCP (grasp point):
        # a shell spanning 0..TCP_OFFSET collides with the grasped object first
        # and physically blocks the TCP from reaching the grasp pose.
        nxt = kin._CHAIN[index][0] if index < 6 else (0.06, 0.0, 0.0)
        out.append(f'<body name="{arm}_link{index}" pos="{_fmt(pos)}" euler="{_fmt(euler)}">')
        out.append(f'<joint name="{arm}_joint{index}" type="hinge" axis="{_fmt(axis)}" '
                   f'range="{lo:.10g} {hi:.10g}"/>')
        out.append(f'<geom name="{arm}_motor{index}" type="cylinder" size="0.033 0.026" '
                   f'rgba="0.16 0.17 0.19 1" material="mat_motor"/>')
        out.append(f'<geom name="{arm}_link{index}_shell" type="capsule" '
                   f'fromto="0 0 0 {_fmt(nxt)}" size="0.023" material="mat_aluminum"/>')
        if index == 2:
            out.append(f'<geom name="{arm}_id_ring" type="cylinder" size="0.036 0.006" '
                       f'pos="0.01 0 0" rgba="{ring}"/>')
        if index == 6:
            out.append(f'<site name="{arm}_tcp" pos="{kin.TCP_OFFSET:.10g} 0 0"/>')
            out.append(f'<body name="{arm}_tcp_marker" pos="{kin.TCP_OFFSET:.10g} 0 0"/>')
            out.append(f'<camera name="cam_{arm}_wrist" pos="0.06 0 0.10" '
                       f'mode="targetbody" target="{arm}_tcp_marker" fovy="70"/>')
            for side, sign in (("left", 1), ("right", -1)):
                out.append(f'<body name="{arm}_finger_{side}" pos="{kin.TCP_OFFSET:.10g} 0 0">')
                out.append(f'<joint name="{arm}_finger_{side}_joint" type="slide" '
                           f'axis="0 {sign} 0" range="0 {FINGER_TRAVEL}"/>')
                out.append(f'<geom name="{arm}_finger_{side}_pad" type="box" '
                           f'size="0.016 0.006 0.022" pos="0.012 0 0" condim="4" '
                           f'friction="1.5 0.01 0.002" solref="0.004 1" '
                           f'solimp="0.95 0.99 0.001" rgba="0.10 0.10 0.11 1"/>')
                out.append('</body>')
        # Do NOT close here: link bodies must stay open so the next link nests
        # inside this one, forming the real serial chain (not base siblings).
    for _ in kin._CHAIN:
        out.append('</body>')
    out.append('</body>')
    return "\n".join(out)


def _actuators_xml() -> str:
    out = ['<actuator>']
    for arm in kin.ARMS:
        for index in range(1, 7):
            lo, hi = kin.JOINT_LIMITS[index - 1]
            out.append(f'<position name="{arm}_joint{index}_act" joint="{arm}_joint{index}" '
                       f'kp="320" kv="28" forcerange="-45 45" ctrlrange="{lo:.10g} {hi:.10g}"/>')
        for side in ("left", "right"):
            out.append(f'<position name="{arm}_finger_{side}_act" '
                       f'joint="{arm}_finger_{side}_joint" kp="120" kv="12" '
                       f'forcerange="-25 25" ctrlrange="0 {FINGER_TRAVEL}"/>')
    out.append('</actuator>')
    return "\n".join(out)


def _object_xml(spec: dict) -> str:
    oid = spec["object_id"]
    kind = spec.get("kind", "block")
    xyz = spec["xyz"]
    yaw = float(spec.get("yaw", 0.0))
    size = float(spec.get("size", 0.04))
    height = float(spec.get("height", 0.04))
    digit = spec.get("digit")
    appearance = (f'material="mat_digit_{int(digit)}"' if digit is not None
                  else f'rgba="{_rgba(spec.get("color", "gray"))}"')
    if kind in ("peg", "cylinder"):
        geom = (f'<geom name="{body_name_for(oid)}_geom" type="cylinder" '
                f'size="{size / 2:.5f} {height / 2:.5f}" mass="{BLOCK_MASS}" {appearance}/>')
    else:
        geom = (f'<geom name="{body_name_for(oid)}_geom" type="box" '
                f'size="{size / 2:.5f} {size / 2:.5f} {height / 2:.5f}" '
                f'mass="{BLOCK_MASS}" {appearance}/>')
    return (f'<body name="{body_name_for(oid)}" pos="{_fmt(xyz)}" euler="0 0 {yaw:.8g}">'
            f'<freejoint/>{geom}</body>')


def _slot_frame_xml(center) -> str:
    """Four-wall precision slot (real collision) centred at the peg target."""
    cx, cy, cz = (float(v) for v in center)
    inner, wall, height = 0.024, 0.008, 0.02
    z = cz - height / 2
    out = []
    for index, (dx, dy, sx, sy) in enumerate((
            (inner + wall / 2, 0.0, wall / 2, inner + wall),
            (-(inner + wall / 2), 0.0, wall / 2, inner + wall),
            (0.0, inner + wall / 2, inner, wall / 2),
            (0.0, -(inner + wall / 2), inner, wall / 2)), start=1):
        out.append(f'<geom name="slot_wall{index}" type="box" '
                   f'pos="{cx + dx:.6f} {cy + dy:.6f} {z:.6f}" '
                   f'size="{sx:.5f} {sy:.5f} {height / 2:.5f}" rgba="0.35 0.37 0.40 1"/>')
    return "\n".join(out)


def build_scene_assets(objects_spec) -> dict[str, bytes]:
    """Procedurally rendered digit textures (white tile, dark glyph) as PNG bytes.

    Passed as the ``assets`` mapping to ``mujoco.MjModel.from_xml_string`` so no
    mesh/texture files ever touch the repository.
    """
    assets: dict[str, bytes] = {}
    digits = sorted({int(spec["digit"]) for spec in objects_spec if spec.get("digit") is not None})
    if not digits:
        return assets
    from PIL import Image, ImageDraw, ImageFont

    for digit in digits:
        image = Image.new("RGB", (128, 128), (245, 245, 240))
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.load_default(size=88)
        except TypeError:  # older Pillow: bitmap default font
            font = ImageFont.load_default()
        draw.text((64, 64), str(digit), fill=(20, 20, 20), anchor="mm", font=font)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        assets[f"digit_{digit}.png"] = buffer.getvalue()
    return assets


def _contact_excludes_xml() -> str:
    # Disable intra-arm self-collision (decor geometries overlap by design and
    # would otherwise jam the servos); finger pads start geometrically coincident
    # at zero opening, so pad-pad contacts are excluded too (pad-object contacts
    # stay live). Arm-vs-table / arm-vs-object contacts remain live.
    out = ['<contact>']
    for arm in kin.ARMS:
        bodies = ([f"{arm}_base"] + [f"{arm}_link{i}" for i in range(1, 7)]
                  + [f"{arm}_finger_{side}" for side in ("left", "right")])
        for i, first in enumerate(bodies):
            for second in bodies[i + 1:]:
                out.append(f'<exclude body1="{first}" body2="{second}"/>')
    out.append('</contact>')
    return "\n".join(out)


def build_scene_xml(task_family: str = "stack_blocks", objects_spec=(),
                    targets_spec: dict | None = None, equation: dict | None = None) -> str:
    """Build the full MJCF document for one episode layout."""
    targets_spec = targets_spec or {}
    digit_materials = []
    for spec in objects_spec:
        digit = spec.get("digit")
        if digit is not None:
            name = f"digit_{int(digit)}"
            entry = (f'<texture name="tex_{name}" type="2d" file="{name}.png"/>'
                     f'<material name="mat_{name}" texture="tex_{name}"/>')
            if entry not in digit_materials:
                digit_materials.append(entry)

    table_cx = (kin.TABLE_X[0] + kin.TABLE_X[1]) / 2
    table_cy = (kin.TABLE_Y[0] + kin.TABLE_Y[1]) / 2
    table_hx = (kin.TABLE_X[1] - kin.TABLE_X[0]) / 2
    table_hy = (kin.TABLE_Y[1] - kin.TABLE_Y[0]) / 2
    markers = []
    for object_id, xyz in targets_spec.items():
        x, y, z = (float(v) for v in xyz)
        markers.append(f'<geom name="target_{body_name_for(object_id)}" type="cylinder" '
                       f'pos="{x:.6f} {y:.6f} {kin.TABLE_Z + 0.0008:.6f}" size="0.036 0.0006" '
                       f'contype="0" conaffinity="0" material="mat_target"/>')
    slot = ""
    if task_family == "insert_peg_slot":
        center = targets_spec.get("peg") or next(iter(targets_spec.values()), None)
        if center is not None:
            slot = _slot_frame_xml(center)

    parts = [
        '<mujoco model="zygos_arx5_dual_arm">',
        '<compiler angle="radian" coordinate="local"/>',
        # Offscreen framebuffer must cover the 1280x720 native recording canvas;
        # MuJoCo's 640x480 default fails session creation when record_video=True.
        '<visual><global offwidth="1280" offheight="720"/></visual>',
        '<option timestep="0.002" gravity="0 0 -9.81" integrator="implicit"/>',
        '<default><joint damping="0.4" armature="0.1"/>'
        '<geom condim="3" friction="0.9 0.01 0.002" solref="0.006 1"/></default>',
        '<asset>',
        '<texture name="tex_table" type="2d" builtin="checker" width="256" height="256" '
        'rgb1="0.22 0.24 0.27" rgb2="0.30 0.32 0.35"/>',
        '<material name="mat_table" texture="tex_table" texrepeat="6 6" '
        'specular="0.2" shininess="0.2"/>',
        '<material name="mat_aluminum" rgba="0.62 0.65 0.70 1" specular="0.6" shininess="0.5"/>',
        '<material name="mat_motor" specular="0.5" shininess="0.4"/>',
        '<material name="mat_target" rgba="0.10 0.85 0.35 0.5" emission="0.5"/>',
        *digit_materials,
        '</asset>',
        '<worldbody>',
        '<light name="key_spot" pos="0.1 -0.3 2.1" dir="0 0.15 -1" castshadow="true" '
        'diffuse="0.95 0.95 0.95" specular="0.4 0.4 0.4"/>',
        '<light name="fill" pos="-1.2 0.8 1.5" dir="0.6 -0.4 -0.6" '
        'diffuse="0.45 0.48 0.55" castshadow="false"/>',
        '<light name="ambient_dir" directional="true" dir="0.2 0.3 -1" diffuse="0.3 0.3 0.32"/>',
        '<geom name="floor" type="plane" size="4 4 0.1" pos="0 0 0" rgba="0.13 0.14 0.16 1"/>',
        f'<body name="workbench" pos="{table_cx:.6f} {table_cy:.6f} {kin.TABLE_Z:.6f}">',
        f'<geom name="tabletop" type="box" pos="0 0 {-TABLE_THICKNESS / 2:.6f}" '
        f'size="{table_hx:.6f} {table_hy:.6f} {TABLE_THICKNESS / 2:.6f}" material="mat_table"/>',
        '<geom name="bench_leg1" type="box" pos="-0.55 -0.42 -0.38" size="0.03 0.03 0.36" '
        'rgba="0.20 0.21 0.24 1"/>',
        '<geom name="bench_leg2" type="box" pos="0.55 -0.42 -0.38" size="0.03 0.03 0.36" '
        'rgba="0.20 0.21 0.24 1"/>',
        '<geom name="bench_leg3" type="box" pos="-0.55 0.42 -0.38" size="0.03 0.03 0.36" '
        'rgba="0.20 0.21 0.24 1"/>',
        '<geom name="bench_leg4" type="box" pos="0.55 0.42 -0.38" size="0.03 0.03 0.36" '
        'rgba="0.20 0.21 0.24 1"/>',
        '</body>',
        f'<camera name="cam_head" pos="0 -1.30 1.62" mode="targetbody" target="workbench" fovy="55"/>',
        f'<camera name="cam_demo_iso" pos="1.28 -1.42 1.42" mode="targetbody" '
        f'target="workbench" fovy="45"/>',
        *markers,
        slot,
        *(_object_xml(spec) for spec in objects_spec),
        *(_arm_xml(arm) for arm in kin.ARMS),
        '</worldbody>',
        _contact_excludes_xml(),
        _actuators_xml(),
        '</mujoco>',
    ]
    if equation:
        parts.insert(1, f'<!-- equation: {equation} -->')
    return "\n".join(part for part in parts if part)


__all__ = ["CAMERAS", "FINGER_TRAVEL", "body_name_for", "build_scene_assets", "build_scene_xml"]
