"""Stage 3: Tier-2 MuJoCo backend physics guards.

All tests are written offline and guarded by ``pytest.importorskip("mujoco")``:
without the package they are SKIPPED (documented, never silently passed); with
it they are the hard Stage 6 gate — FK alignment < 1 mm, real-physics stacking,
a skewed release MUST topple and fail, non-target displacement is caught, and
RGB/depth artifacts are real renders.
"""
from __future__ import annotations

import io

import numpy as np
import pytest

mujoco = pytest.importorskip("mujoco")

from python.astra_embodied import kinematics_arx5 as kin
from python.astra_embodied.sim_backend_mujoco import MujocoTabletopDualArmBackend


def _move(backend, xyz, pitch=45):
    result = backend._move_to({"arm": "left", "xyz": list(xyz), "pitch": pitch, "path": "direct"})
    assert result.get("ok"), result
    return result


def _pick_place(backend, text, target):
    loc = backend._locate({"text": text})
    assert loc["found"], loc
    c = loc["center_xyz"]
    _move(backend, [c[0], c[1], c[2] + 0.10])
    _move(backend, c)
    grasp = backend._set_gripper({"arm": "left", "cmd": "close"})
    assert grasp["holding"], grasp
    _move(backend, [c[0], c[1], c[2] + 0.10])
    _move(backend, [target[0], target[1], target[2] + 0.10])
    # Real physics: the held block hangs below the TCP (its top face is at the
    # grasp point), so moving the TCP all the way to `target` would press the
    # block into the support and jam the servo. Approach with a small clearance
    # and let gravity complete the placement on release.
    _move(backend, [target[0], target[1], target[2] + 0.03])
    backend._set_gripper({"arm": "left", "cmd": "open"})
    # Vertical retreat before any lateral travel: leaving at placement height
    # would sweep the gripper through the already-placed stack (real contacts).
    _move(backend, [target[0], target[1], target[2] + 0.12])


def test_mjcf_fk_matches_kinematics_arx5_within_1mm():
    backend = MujocoTabletopDualArmBackend("stack_blocks", seed=0)
    rng = np.random.default_rng(7)
    for _ in range(20):
        q = np.array([rng.uniform(lo, hi) for lo, hi in kin.JOINT_LIMITS])
        for arm in kin.ARMS:
            backend.data.qpos[backend._qpos_adrs[arm]] = q
            mujoco.mj_forward(backend.model, backend.data)
            pose = kin.fk(arm, q)
            link6 = np.array(backend.data.xpos[backend._link6_id[arm]])
            assert np.linalg.norm(link6 - pose[:3, 3]) < 0.001
            tcp = np.array(backend.data.site_xpos[backend._tcp_site[arm]])
            assert np.linalg.norm(tcp - kin.tcp(pose)) < 0.001
    backend.close()


def test_mujoco_pick_and_place_stack_blocks_real_physics():
    backend = MujocoTabletopDualArmBackend("stack_blocks", seed=0)
    _pick_place(backend, "red block", (0.0, 0.05, 0.785))
    _pick_place(backend, "yellow block", (0.0, 0.05, 0.825))
    _pick_place(backend, "blue block", (0.0, 0.05, 0.865))
    backend._home({"arm": "both"})
    judge = backend.verify_physical()
    assert judge["solved"] is True, judge
    assert judge["backend_tier"] == "tier2_mujoco"
    assert judge["max_linear_velocity"] < 0.02
    backend.close()


def test_mujoco_unaligned_drop_topples_and_fails_verify():
    backend = MujocoTabletopDualArmBackend("stack_blocks", seed=0)
    _pick_place(backend, "red block", (0.0, 0.05, 0.785))
    # 3.5 cm lateral offset: the centre of mass leaves the support polygon, so
    # real gravity topples the block.  A fake backend would still report solved.
    _pick_place(backend, "yellow block", (0.035, 0.05, 0.825))
    _pick_place(backend, "blue block", (0.0, 0.05, 0.865))
    backend._home({"arm": "both"})
    judge = backend.verify_physical()
    assert judge["solved"] is False, judge
    yellow = next((p for p in judge["placements"] if "yellow" in p["object_id"]), None)
    assert yellow is not None and yellow["closed"] is False
    backend.close()


def test_mujoco_non_target_collision_displaces_and_fails():
    backend = MujocoTabletopDualArmBackend("align_blocks", seed=0)
    non_target = next(oid for oid, obj in backend.objects.items() if not obj.is_target)
    dof = backend._obj_dof[non_target]
    # A real physical shove (initial velocity): the non-target slides and the
    # authoritative judge must catch the displacement — no tolerance cheating.
    backend.data.qvel[dof] = 1.2
    backend._step(60)
    judge = backend.verify_physical()
    assert non_target in judge["non_target_displaced"], judge
    assert judge["solved"] is False
    backend.close()


def test_mujoco_rgb_and_depth_artifacts_valid():
    from PIL import Image

    backend = MujocoTabletopDualArmBackend("stack_blocks", seed=0)
    data = backend.artifact("rgb_cam_head_low.png")
    image = Image.open(io.BytesIO(data))
    assert image.size == (320, 240)
    pixels = np.asarray(image, dtype=np.float64)
    assert pixels.std() > 5.0  # not a black or blank frame
    world = np.load(io.BytesIO(backend.artifact("world_low.npz")))["world"]
    assert world.shape == (240, 320, 3)
    # Pixel (200,160) looks past the near table edge onto the floor (z~0), so the
    # tabletop assertion uses the centre pixel, which provably hits the tabletop.
    assert abs(float(world[120, 160, 2]) - kin.TABLE_Z) < 0.06  # tabletop region
    assert abs(float(world[200, 160, 2])) < 0.06  # floor beyond the near edge
    backend.close()


def test_mujoco_video_recording_survives_initial_settling():
    backend = MujocoTabletopDualArmBackend("solve_equation", seed=0, record_video=True)
    try:
        assert backend._frames
        assert set(backend.initial_xyz) == set(backend.objects)
    finally:
        backend.close()


def test_mujoco_equation_targets_exist_for_all_rsi_regression_seeds():
    for seed in (0, 42, 101, 202, 303):
        backend = MujocoTabletopDualArmBackend("solve_equation", seed=seed)
        try:
            answer = backend.equation["answer"]
            assert 0 <= answer <= 9
            assert f"digit {answer}" in backend.objects
            assert f"digit {answer}" in backend.targets
            assert backend.verify_physical()["solved"] is False
            if seed == 0:
                assert backend.equation == {"a": 7, "c": 12, "answer": 5}
        finally:
            backend.close()


@pytest.mark.parametrize("family", ["stack_blocks", "align_blocks", "solve_equation",
                                    "insert_peg_slot", "organize_table", "count_and_sort"])
def test_mujoco_all_6_task_families_initialize_and_settle(family):
    backend = MujocoTabletopDualArmBackend(family, seed=0)
    judge = backend.verify_physical()
    assert isinstance(judge["solved"], bool)
    assert judge["max_linear_velocity"] < 0.02
    for obj in backend.objects.values():
        assert obj.xyz[2] > 0.5  # nothing exploded or fell through the table
    backend.close()
