# v1.5-embodied-agentarts 跨模块接口契约（冻结稿 v1）

> 冻结日期：2026-12-01。Phase 1（Python 具身轨道）与 Phase 2（TS 控制面轨道）以此契约为准并行开发。
> 任何字段变更须三端（TS / Python / Web）书面同步，并记入《融合工作日志》。

## 0. 总则

- 线协议标识：`1.5-embodied-agentarts`；`maxFrameBytes = 65536` 不变。
- 图像**绝不**进入 JSON-RPC 帧，只传内容寻址引用 `{ frameId, camera, sha256, resolution }`。
- `detectUnsafeNumbers` 对 v1.5 启用全帧 `allowFiniteFloats = true`（NaN/Infinity 仍非法）。
- 证据四级：`EXACT_KINEMATIC` > `SENSOR_VERIFIED` > `VISUAL_ESTIMATE` > `VLA_HEURISTIC`，不越级。
- 有状态物理执行**禁缓存**；超时/断连即 `OUTCOME_UNKNOWN` 锁死，禁止自动重放。

## 1. RobotBase 公共方法签名（政策代码可见的 `robo` API）

```python
class RobotBase:
    NAME: ClassVar[str]
    VLA_PRIMITIVES: ClassVar[tuple[str, ...]] = ()
    CAMERAS: ClassVar[tuple[str, ...]] = ("cam_head", "cam_left_wrist", "cam_right_wrist")
    PRIMITIVE_SETS = ("full", "no-vla")

    @property
    def task(self) -> str: ...                      # 权威任务指令
    @property
    def done(self) -> bool: ...                     # 环境成功谓词（sticky）
    def state(self, step: int = -1) -> ArmState: ...        # 本体感知状态（冻结 dataclass）
    def image(self, camera: str, *, resolution: str = "high", step: int = -1) -> np.ndarray: ...
    def world_map(self, camera: str, *, resolution: str = "high", step: int = -1) -> np.ndarray: ...
    def show(self, camera: str) -> None: ...        # 按需视觉：本轮回传该相机图像
    def artifact(self, name: str, *, step: int = -1) -> bytes: ...

    # 具身子类（DualArmRobot）扩展：
    def move_to(self, xyz, *, arm: str, pitch=90.0, yaw=0.0, roll=0.0,
                gripper: float | None = None, path: str = "line") -> MotionResult: ...
    def set_gripper(self, arm: str, cmd: str, opening: float | None = None) -> GripperResult: ...
    def home(self, arm: str) -> MotionResult: ...   # arm: "left" | "right" | "both"
    def locate(self, text: str, *, camera: str = "cam_head") -> LocateResult: ...
    def back_project(self, row: int, col: int, *, camera: str) -> BackProjectResult: ...
```

- 所有原语返回**冻结 dataclass**，且必含 `evidence_tier: str` 字段。
- `EpisodeFinished(BaseException)`：reason ∈ `terminated | truncated | timeout | cancelled`，
  政策代码 `except Exception` 不得吞掉。
- 账本：`Ledger.open(tool, kwargs, stateful=...)` → `CallRecord`；
  导出 `calls.jsonl`；`CallRecord` 增加 `evidence_tier` 记录位。

## 2. 六个具身 MCP 工具 Schema（streamableHttp）

统一约定：`session_id` 为会话主键；错误返回闭集拒绝码，不泄露宿主机信息。

| 工具 | 副作用 | cacheable | 输入（核心字段） | 输出（核心字段） |
|------|--------|-----------|------------------|------------------|
| `embodied_observe` | 只读 | 同 step 允许 | `session_id, cameras: string[], include_images: bool` | `joints, tcp, scene_summary, image_refs[], evidence_tier=SENSOR_VERIFIED` |
| `embodied_kinematic_precheck` | 无副作用预检 | **允许** | `arm, target_xyz[3], pitch, yaw, roll, path` | `reachable, collides, violations[], alternatives[], evidence_tier=EXACT_KINEMATIC` |
| `embodied_python_cell` | **有状态执行** | **禁止** | `session_id, code, images_policy` | `stdout, stderr, exception, primitive_calls[], env_steps, sandbox_flags[], images[]` |
| `embodied_verify_scene` | 只读审计 | 禁止跨动作 | `session_id, obligation_ids[]` | `results[{obligation_id, closed, deviation_m, evidence_tier}], open_obligations[]` |
| `embodied_distill_skill` | 写技能库 | 禁止 | `session_id, task_family, skill_name` | `skill_code, audit_flags[], seed_regression{pass,total}, skill_sha256` |
| `embodied_finish` | 终态提交 | 禁止 | `session_id, status, summary` | `accepted, final_status`（必选义务未闭合时强制 `WITHHELD`） |
| `zygos_math_asset`（联动） | 只读计算 | 允许 | `asset_id, target, input` | 复用 `use_math_asset`，`evidence_tier=EXACT_FOR_INPUT` |

预算：单 Cell `max_seconds <= 30`、`max_bytes <= 65536`；会话级 `maxCells 1..40`、
`maxPrechecks 0..64`、`maxEnvSteps 100..20000`（v1.4 数学默认 `6/2` 效果配额零变更）。

## 3. SessionLog 新增 5 类事件（全部计入 `data.__chain` SHA-256 链）

| kind | 必备字段 |
|------|----------|
| `PERCEPTION_FRAME` | `session_id, camera, frame_id, sha256, resolution, step, evidence_tier` |
| `PYTHON_CELL` | `session_id, cell_index, code_sha256, sandbox_flags[], env_steps, elapsed_s, outcome` |
| `KINEMATIC_CHECK` | `session_id, arm, target_xyz, reachable, collides, violations[], cache_hit` |
| `MOTION_RECEIPT` | `session_id, tool, arm, ok, evidence_tier, final_dist_m, outcome(OUTCOME_UNKNOWN 时锁死)` |
| `RSI_DISTILL` | `session_id, task_family, skill_name, skill_sha256, seed_regression, admitted` |

## 4. DomainPlugin 钩子（TS 侧，薄适配 < 600 行）

```ts
interface DomainPlugin {
  readonly domainId: "math" | "embodied";
  compileContract(problem, contextMeta?): P2Contract;            // M1：具身义务 DAG
  buildR0RolePrompts(contract): Record<string, R0RolePrompt>;    // R0：三方安全会审
  routeKnowledgeAndTools(contract, catalog, observations): DomainRouteAdvice; // 6 维物理路由
  canonicalCandidateKey(proposal: string): string;
  extractSelfCertificate(packet): DomainSelfCert;
  evaluateClosureDefects(contract, packet, observations): DomainClosureDefect[]; // 8 类物理闭合
  validateMonotonicRepair(parentDefects, childDefects, actionDiff): { admitted, reason };
}
```

- 具身义务 DAG：`TARGET_GROUNDED → KINEMATIC_SAFE → GRASP_CONFIRMED → PLACEMENT_ACCURATE → NO_COLLATERAL_DAMAGE → ARMS_HOMED → SCENE_VERIFIED`。
- R0 角色：`SCENE_GROUNDING` / `KINEMATIC_SAFETY` / `SKILL_MCP_COVERAGE`。
- 严格交付：权威 `EXACT_KINEMATIC` 认证 + 全部必选义务闭合 → `strictAcceptance: "PERFORMED"`；否则 `WITHHELD` + 未闭合义务清单。

## 5. Web 事件与 DTO 同步点

- `KNOWN_EVENT_KINDS` 增补：`R0_REVIEW` + 上述 5 类具身事件。
- `RunRequestDto` 具身模式放宽：`max_cells <= 40`。
- 新增只读接口：`GET /api/runs/{run_id}/frames/{frame_id}`（L3 产物安全读取）。
