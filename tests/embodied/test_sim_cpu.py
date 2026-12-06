"""End-to-end tests for the Tier-1 CPU simulation backend (offline, no GPU).

Grasp/place poses use pitch=45.  A full workspace scan over every grasp,
placement and transit point of the three tasks shows pitch=45 reaches all 19
key points (<=0.5 mm), while pitch=60 misses five high transit points and
pitch=90 only works near the arms (ARX-X5 wrist joint limits).
"""
from __future__ import annotations

import numpy as np
import pytest

from python.astra_embodied import kinematics_arx5 as kin
from python.astra_embodied.backend import Ledger
from python.astra_embodied.robot_base import DualArmRobot
from python.astra_embodied.sim_backend_cpu import BLOCK_H, CpuTabletopDualArmBackend

GRASP_PITCH = 45.0


def make(task="stack_blocks", seed=0):
    backend = CpuTabletopDualArmBackend(task, seed=seed)
    return backend, DualArmRobot(backend, ledger=Ledger())


def pick_place(robo, text, target):
    loc = robo.locate(text)
    assert loc.found, f"cannot locate {text}"
    center = list(loc.center_xyz)
    above = [center[0], center[1], center[2] + 0.10]
    assert robo.move_to(above, arm="left", pitch=GRASP_PITCH, path="direct").ok
    assert robo.move_to(center, arm="left", pitch=GRASP_PITCH, path="direct").ok
    grip = robo.set_gripper("left", "close")
    assert grip.holding, f"grasp failed for {text}"
    assert grip.width_m > 0
    assert robo.move_to(above, arm="left", pitch=GRASP_PITCH, path="direct").ok
    over = [target[0], target[1], target[2] + 0.10]
    assert robo.move_to(over, arm="left", pitch=GRASP_PITCH, path="direct").ok
    assert robo.move_to(list(target), arm="left", pitch=GRASP_PITCH, path="direct").ok
    robo.set_gripper("left", "open")


def test_stack_blocks_full_episode_with_homing():
    backend, robo = make()
    for color in ("red", "yellow", "blue"):
        pick_place(robo, f"{color} block", backend.targets[f"{color} block"].xyz)
    assert not backend.solved(), "must not report success before arms are homed"
    robo.home("both")
    assert backend.solved()
    judge = backend.verify_physical()
    assert judge["arms_homed"] and judge["grippers_open"]
    assert all(p["deviation_m"] < 0.015 for p in judge["placements"])
    assert len(robo._ledger.records) > 10
    assert backend.env_steps() > 0


def test_align_blocks_with_protected_cluster():
    backend, robo = make("align_blocks", seed=3)
    for index in range(3):
        object_id = f"block {index + 1}"
        pick_place(robo, object_id, backend.targets[object_id].xyz)
    robo.home("both")
    assert backend.solved()
    assert backend.verify_physical()["non_target_displaced"] == []


def test_non_target_displacement_blocks_success():
    backend, robo = make("align_blocks", seed=3)
    for index in range(3):
        object_id = f"block {index + 1}"
        pick_place(robo, object_id, backend.targets[object_id].xyz)
    backend.objects["cluster 1"].xyz = backend.objects["cluster 1"].xyz + np.array([0.1, 0.0, 0.0])
    robo.home("both")
    assert not backend.solved()
    assert "cluster 1" in backend.verify_physical()["non_target_displaced"]


def test_solve_equation_exposes_generated_instruction_without_answer():
    backend, _ = make("solve_equation", seed=0)
    equation = backend.equation
    assert backend.instruction == (
        f"{equation['a']} + ? = {equation['c']}: place the answer digit in the slot"
    )
    assert str(equation["answer"]) not in backend.instruction.split(":")[0].split("=")[0]


def test_solve_equation_correct_digit():
    backend, robo = make("solve_equation", seed=0)
    answer = backend.equation["answer"]
    assert backend.equation["a"] + answer == backend.equation["c"]
    pick_place(robo, str(answer), backend.targets[f"digit {answer}"].xyz)
    robo.home("both")
    assert backend.solved()


def test_solve_equation_wrong_digit_rejected():
    backend, robo = make("solve_equation", seed=0)
    answer = backend.equation["answer"]
    wrong = (answer + 1) % 10
    pick_place(robo, str(wrong), backend.targets[f"digit {answer}"].xyz)
    robo.home("both")
    assert not backend.solved(), "wrong digit must never be judged as success"


def test_below_table_motion_refused():
    _, robo = make()
    result = robo.move_to([0.0, 0.0, kin.TABLE_Z - 0.12], arm="left", pitch=90, path="direct")
    assert not result.ok


def test_line_path_short_descent_and_grasp():
    backend, robo = make()
    loc = robo.locate("red block")
    center = list(loc.center_xyz)
    above = [center[0], center[1], center[2] + 0.08]
    assert robo.move_to(above, arm="left", pitch=GRASP_PITCH, path="direct").ok
    assert robo.move_to(center, arm="left", pitch=GRASP_PITCH, path="line").ok
    grip = robo.set_gripper("left", "close")
    assert grip.holding == "red block"


def test_locate_ambiguity_and_missing():
    _, robo = make("solve_equation", seed=0)
    result = robo.locate("block")
    assert result.found and result.ambiguous
    assert len(result.candidates) == 10
    assert not robo.locate("purple cube").found


def test_artifacts_decode_as_image_and_world_map():
    backend, robo = make()
    data = backend.artifact("rgb_cam_head_high.png")
    assert data[:4] == b"\x89PNG"
    image = robo.image("cam_head")
    assert image.shape == (480, 640, 3)
    world = robo.world_map("cam_head")
    assert world.shape == (480, 640, 3)
    assert float(world[:, :, 2].max()) > kin.TABLE_Z
    wrist = robo.image("cam_left_wrist", resolution="low")
    assert wrist.shape == (240, 320, 3)


def test_back_project_returns_object_center():
    backend, robo = make()
    obj = backend.objects["red block"]
    row, col = backend._xy_to_pixel(obj.xyz[:2], 640, 480)
    result = robo.back_project(row, col, camera="cam_head")
    assert result.valid
    assert np.linalg.norm(np.asarray(result.world_xyz) - obj.xyz) < 0.02
