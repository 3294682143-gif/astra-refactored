# Zygos-Embodied MCP 工具接口与错误码规范

> 传输：streamableHttp（stateless + JSON 响应），`POST /mcp/`，JSON-RPC 2.0。
> 服务：`zygos-embodied` v0.2.0；实现：`python/astra_embodied/mcp_server.py`。
> 生产部署：`ArmMcpServer`（uvicorn）；本地沙箱测试：ASGI TestClient（无 socket）。
> 注册：AgentArts MCP Gateway，清单见 `python/astra_agentarts/mcp_gateway_manifest.json`。

## 1. 通用约定

- 会话主键 `session_id`；任务族 `task_family ∈ {stack_blocks, align_blocks, solve_equation}`；`seed` 决定确定性布局。
- 证据四级：`EXACT_KINEMATIC` > `SENSOR_VERIFIED` > `VISUAL_ESTIMATE` > `VLA_HEURISTIC`（R-4 不越级）。
- 缓存策略（R-3）：`embodied_observe` / `embodied_kinematic_precheck` / `zygos_math_asset` 可缓存；`embodied_python_cell` / `embodied_verify_scene` / `embodied_distill_skill` / `embodied_finish` **禁缓存**。
- 图像仅以内容寻址引用 `{camera, sha256, data(base64 PNG)}` 或 frameRef 返回，不进入 JSON-RPC 帧。

## 2. 工具明细

### 2.1 embodied_observe（只读，可缓存）
- 输入：`session_id, cameras[]?, include_images?, task_family?, seed?`
- 返回：`joints, tcp, gripper, step, scene_summary[{object_id,color,digit,xyz,held_by}], image_refs[], evidence_tier=SENSOR_VERIFIED`

### 2.2 embodied_kinematic_precheck（无副作用预检，内容寻址缓存）
- 输入：`arm, target_xyz[3], pitch?=45, yaw?=0, roll?=0, path?`
- 返回：`reachable, collides, violations[], pos_err_m, rot_err_deg, alternatives[{pitch,yaw,pos_err_m}], cache_hit, evidence_tier=EXACT_KINEMATIC`
- 说明：可达域实证 pitch≤45 全域可达；不可达时给出至多 3 个替代位姿。

### 2.3 embodied_python_cell（有状态物理执行，禁缓存）
- 输入：`session_id, code, images_policy?, task_family?, seed?`
- 返回：`stdout, stderr, exception, refused, sandbox_flags[], primitive_calls, env_steps, outcome, images[], solved`
- 执行模型：AST 前审（RobotCellExecutionGate）→ 独立子进程 Worker（RoboRpcProxy）→ Host 原语执行并记 Ledger。
- 单 Cell 限制：`max_seconds ≤ 30`、`max_bytes ≤ 65536`；超时看门狗强杀并锁死会话。

### 2.4 embodied_verify_scene（只读审计，禁跨动作缓存）
- 输入：`session_id, obligation_ids[]?`（默认全 7 类）
- 返回：`results[{obligation_id, closed, deviation_m, evidence_tier}], judge{placements, non_target_displaced, arms_homed, grippers_open, solved}, open_obligations[]`
- 义务映射：TARGET_GROUNDED（有 locate 命中记录）、KINEMATIC_SAFE（无碰撞回执）、GRASP_CONFIRMED（夹爪持有记录）、PLACEMENT_ACCURATE（目标偏差≤0.015m）、NO_COLLATERAL_DAMAGE（非目标零移位）、ARMS_HOMED（双臂 home 且夹爪>0.8）、SCENE_VERIFIED（环境裁判 solved）。

### 2.5 embodied_distill_skill（写技能库，禁缓存）
- 输入：`session_id, task_family, skill_name`
- 返回：`admitted, skill_code, audit_flags[], seed_regression{pass,total,details[]}, skill_sha256`
- 入库双门禁：静态审计零高危 + 3 个未见种子回归 ≥2 通过且零碰撞；产物 `rsi_skills/{name}.py/.json`。

### 2.6 embodied_finish（终态提交，禁缓存）
- 输入：`session_id, status, summary?`
- 返回：`accepted, final_status`。**任一必选义务未闭合 → 强制 `WITHHELD` + open_obligations**，即便调用方声称成功。

### 2.7 zygos_math_asset（数理联动，可缓存）
- 输入：`asset_id ∈ {solve_linear, is_prime, parity}, input{}`
- 返回：`answer{}, evidence_tier=EXACT_FOR_INPUT`（Fraction 精确解 / 试除素数判定 / 奇偶）。

## 3. 错误码（闭集，不泄露宿主机信息）

| 错误码 | 含义 | 触发示例 |
|--------|------|----------|
| `SANDBOX_DENIED_IMPORT` | 禁用模块 | import os/sys/subprocess/socket/pathlib 等 24 个 |
| `SANDBOX_BLOCKED_NAMES` | 内省逃逸 | `__globals__` / `__subclasses__` / `__class__.__mro__`（含字符串常量形式） |
| `SANDBOX_PATH_ESCAPE` | 越界路径 | `open('/etc/passwd')`、`C:/Windows/...` |
| `BUDGET_EXCEEDED` | 预算超限 | max_seconds>30 / max_bytes>65536 / 会话 cell 或 precheck 超限 |
| `CELL_TOO_LARGE` | 单 Cell 超 64KB | — |
| `CELL_SYNTAX_ERROR` | 语法错误/空 Cell | — |
| `SESSION_LOCKED` | 会话被看门狗锁死 | 死循环超时后的后续执行 |
| `OUTCOME_UNKNOWN` | 有状态调用超时/断连锁死（R-3，禁止重放） | 执行超时/Worker 崩溃 |
| `WITHHELD` | 必选义务未闭合的诚实终态 | 未复位/超差/非目标移位 |

## 4. 协议流程（标准 MCP 客户端）

```text
POST /mcp/ {"jsonrpc":"2.0","id":1,"method":"initialize",...}
POST /mcp/ {"jsonrpc":"2.0","method":"notifications/initialized"}   # 202
POST /mcp/ {"jsonrpc":"2.0","id":2,"method":"tools/list"}           # 7 工具
POST /mcp/ {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"embodied_python_cell","arguments":{...}}}
```

测试：`tests/embodied/test_mcp_streamable_http.py`（initialize/list/call 全流程 + 完整 episode + WITHHELD + RSI 蒸馏）。
