"""P1 review fix: the three additional benchmark task families now run
end-to-end on the Tier-1 CPU simulation (insert_peg_slot / organize_table /
count_and_sort), closing the 18-task family coverage gap.
"""
from __future__ import annotations

from python.astra_embodied.backend import Ledger
from python.astra_embodied.robot_base import DualArmRobot
from python.astra_embodied.sim_backend_cpu import CpuTabletopDualArmBackend

GRASP_PITCH = 45.0


def make(task_family, seed=0):
    backend = CpuTabletopDualArmBackend(task_family, seed=seed)
    return backend, DualArmRobot(backend, ledger=Ledger())


def pick_place(robo, text, target):
    # 双臂分工（工作区可达域）：右侧目标用右臂、左侧目标用左臂。
    # 精炼诊断证实：右区目标对左臂是几何不可达（加强迭代原地不动），
    # 因此这类任务必须按目标区位分配手臂，而非单臂硬够。
    arm = "right" if target[0] > 0.02 else "left"
    loc = robo.locate(text)
    assert loc.found, f"cannot locate {text}"
    center = list(loc.center_xyz)
    above = [center[0], center[1], center[2] + 0.10]
    assert robo.move_to(above, arm=arm, pitch=GRASP_PITCH, path="direct").ok
    assert robo.move_to(center, arm=arm, pitch=GRASP_PITCH, path="direct").ok
    grip = robo.set_gripper(arm, "close")
    assert grip.holding, f"grasp failed for {text}"
    assert robo.move_to(above, arm=arm, pitch=GRASP_PITCH, path="direct").ok
    over = [target[0], target[1], target[2] + 0.10]
    assert robo.move_to(over, arm=arm, pitch=GRASP_PITCH, path="direct").ok
    assert robo.move_to(list(target), arm=arm, pitch=GRASP_PITCH, path="direct").ok
    robo.set_gripper(arm, "open")


def test_insert_peg_slot_full_episode():
    backend, robo = make("insert_peg_slot", seed=3)
    pick_place(robo, "peg", backend.targets["peg"].xyz)
    assert not backend.solved()
    robo.home("both")
    assert backend.solved()


def test_organize_table_full_episode():
    backend, robo = make("organize_table", seed=5)
    for object_id in ("tool 1", "tool 2", "supply 1", "supply 2"):
        pick_place(robo, object_id, backend.targets[object_id].xyz)
    robo.home("both")
    assert backend.solved()
    judge = backend.verify_physical()
    assert all(p["closed"] for p in judge["placements"])


def test_count_and_sort_full_episode_with_parity():
    backend, robo = make("count_and_sort", seed=0)
    # 数理联动：奇偶判定是任务核心逻辑（0 为偶数）
    for digit in range(6):
        object_id = f"digit {digit}"
        pick_place(robo, str(digit), backend.targets[object_id].xyz)
    robo.home("both")
    assert backend.solved()
    for digit in range(6):
        obj = backend.objects[f"digit {digit}"]
        if digit % 2 == 1:
            assert obj.xyz[0] < 0, f"odd digit {digit} must land in the left tray"
        else:
            assert obj.xyz[0] > 0, f"even digit {digit} must land in the right tray"
