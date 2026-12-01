# 恢复、单调修复与双臂复位规则手册

> 四段式：适用条件 / 标准操作规程 / 典型误用负例 / 验证边界。

## 1. 适用条件（conditions）

- 适用于抓取滑脱、IK 不可达、阻塞、放置超差、碰撞风险等物理失败的恢复，以及任务收尾复位。

## 2. 标准操作规程（procedure）

### 单调修复（R-5）

1. REPAIR 必须绑定**具体物理失败见证**（`ik_error` / `blocked` / 偏移超差 / 未复位）。
2. 修复必须**显式改变至少一个物理变量**：`xyz / pitch / yaw / roll / arm / gripper / code`。
3. **严禁原地重复同一失败参数**；修复不得引入新的碰撞或连带移位危害。
4. 被抓取物滑脱：先重新 `locate` 再调整抓姿（如 pitch/yaw）后抓取，不得沿原参数再次下压。

### 断连与超时（R-3）

- 有状态物理执行**禁用缓存**；超时/断连立即锁死为 `OUTCOME_UNKNOWN`，**禁止自动重放**（防止二次撞击）。
- 锁死后仅允许只读核验与诚实收尾，不得继续下发有状态动作；新任务须使用新 session。

### 复位与诚实交付

1. 任务结束必须 `home("both")`，且双夹爪张开 > 0.8。
2. 全部必选义务（TARGET_GROUNDED → KINEMATIC_SAFE → GRASP_CONFIRMED → PLACEMENT_ACCURATE → NO_COLLATERAL_DAMAGE → ARMS_HOMED → SCENE_VERIFIED）闭合才可交付 SOLVED。
3. 任一必选义务未闭合：交付 `WITHHELD` + 未闭合义务清单，**严禁谎报成功**。

## 3. 典型误用负例（misuse）

- ❌ 撞桌后原参数重试：属于重复失败参数，直接拒绝。
- ❌ 超时后自动重发同一 cell：可能引发二次物理撞击，必须锁死。
- ❌ 未复位就宣称完成：M5 拒绝交付，输出 WITHHELD。

## 4. 验证边界（verificationBoundary）

- 恢复是否有效由环境裁判复核（偏差、非目标移位、复位状态），不接受模型自评。
- `OUTCOME_UNKNOWN` 的真实物理后果不可知，需要人工/现场确认后方可继续。
