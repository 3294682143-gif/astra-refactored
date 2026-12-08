# 智构（Zygote on AgentArts）

**第十一届华为 ICT 大赛中国创新赛 · 赛题 2《基于华为云 AgentArts 智能体开发平台的 Agent 设计和应用》参赛作品（分支：`feat/embodied-agentarts-v1`）**

**Python 外层彻底解耦与安全裁决 · TypeScript 唯一共享治理核跨领域复用 · PyRUA-Lean 代码化原子执行 · 华为云 AgentArts 全栈闭环**

> **开源团队与项目谱系**：湖北工业大学 · 天轭（Zygos）团队 ｜ 具身分支项目名 **智构（Zygote）**（承袭 `origin/main` 天轭 96 分数学推理双核底座，**原 5,281 行数学主循环与 JSON-RPC v1.4 协议零改动**）
> **官方统一入口**：[`user_agent.py`](user_agent.py) 暴露 `ReasoningAgent(client=..., engine="ts", domain="embodied", backend="mujoco|libero|cpu").solve(problem, metadata)`
> **诚实性红线声明**：
> - **数学域**：严格锁定 `candidate_verified=false`、`strictAcceptance=NOT_PERFORMED`，仅交付经受控算子与审查门禁筛选的机器候选解；
> - **具身域**：绝不采信 VLM/大模型自评或启发式抓持猜想；**仅当真物理裁判 `embodied_verify_scene` 闭合全部必选物理义务后才判定 `SOLVED (PERFORMED)`**，任意未闭合或超时/断连 `OUTCOME_UNKNOWN` 一律锁存重放并诚实交付 `WITHHELD`。

[痛点与破题](#一痛点剖析与破题思路) · [双核架构与红线](#二四层双核系统架构与-5-agent-协同工作流) · [AgentArts 全链路实现](#三华为云-agentarts-全链路技术实现) · [四场景实证与视频](#四四大真双核活体物理场景实证与-15s-演示视频) · [量化指标](#五可量化最终效果指标与评测口径) · [快速开始](#六快速开始与复现指南) · [文档与致谢](#七目录导览文档索引与开源合规声明)

---

## 一、痛点剖析与破题思路

面向工业柔性精密装配、智能实验室器皿转运与数理-物理复合操作等高安全阈值场景，大模型具身智能体普遍存在“推理成本失控、物理越界漏项、平台工具割裂”三大落地难题。我们将自研 **天轭（Zygos）双核可信治理引擎**、北大 **PyRUA-Lean 代码化具身执行范式** 与 **华为云 AgentArts 企业级平台能力** 深度融合，打造具身智能项目 **智构（Zygote）**：

| 核心痛点 | 传统方案典型失效 | 智构（Zygote）破题机制 |
| :--- | :--- | :--- |
| **时延与 Token 爆炸** | 一步一调大模型 Tool-Calling，每步回传多视角大图，长程任务预算迅速耗尽、上下文溢出。 | **PyRUA-Lean 原子 Python Cell + 按需视觉**：模型生成原子级受控 Python 代码在沙箱内组合 `robo` 原语执行，仅异常/歧义时按需 `show()` 回图；思考模式精确可控，单轮推理压至 **0.7–1.7s**。 |
| **幻觉误报与安全漏项** | 纯 VLA/VLM 在半空松夹、撞桌或漏掉最终复位（`home`）时口头宣称“已完成”；重试易引发二次撞击。 | **TS 共享治理核 + 四级物理证据 + 六条工程红线**：M1 编译 7 项物理义务 DAG → R0 三方独立安全会审 → `childDefects` 单调修复真拦截 → 超时即锁存 `OUTCOME_UNKNOWN` 严禁重放。 |
| **领域与平台割裂** | 数学推演与具身控制各自维护重复状态机；缺乏企业级 RAG、统一网关、托管与可复用自演化。 | **双核同源复用 + AgentArts 闭环 + AST 参数化 RSI**：TS 核心原语跨领域复用，Python 外层双 SSOT（`math-assets.json` + `embodied-assets.json`）热插拔；成功轨迹经 3 个未见种子零碰撞回归蒸馏，复用阶段达 **0 LLM 调用 / 0 Token / 2.975s**。 |

---

## 二、四层双核系统架构与 5-Agent 协同工作流

### 2.1 “Py 外层彻底解耦、TS 内核跨领域复用”全景架构

本分支遵循 `origin/main` 经受百题验证的四层“运动员—裁判员”物理隔离设计，在 `packages/*` 抽取/参数化了域无关的 `AgentSession`、`CoreEffectGate`、`CoreR0PanelSession`、`CoreMonotonicRepairGate` 四大共享内核原语，使具身领域经 `EmbodiedDomainPlugin` 与 [`embodied-loop.ts`](apps/stdio-runtime/src/embodied-loop.ts) 跑在同一颗 TS 治理核上，并经 `embodied.math_asset` 在同一控制面调用原数学精确算子：

![智构（Zygote）四层双核架构与 5-Agent 协同全景图](docs/embodied/assets/dual_kernel_embodied_arch.png)

### 2.2 AgentArts Studio 5-Agent 协同与双核交互流

```mermaid
flowchart LR
    U["统一入口 / Web 驾驶舱<br/>ReasoningAgent(engine='ts', domain='embodied')"] --> M1

    subgraph STUDIO["AgentArts Studio 5-Agent 闭环编排（TS 共享治理核 ↔ Python Host）"]
        direction LR
        M1["① M1 契约规划官<br/>编译 7 项义务 DAG<br/>(注入 OBS RAG + 画像)"]
        RSI0{"规划前检索<br/>同 Tier RSI 技能"}
        R0["② R0 安全会审团<br/>GROUNDING / KINEMATIC /<br/>SKILL_COVERAGE 独立裁决"]
        CELL["③ M2 原子执行官<br/>kinematic_precheck +<br/>独立进程沙箱 Cell / math_asset"]
        R5["④ 审计与单调修复官<br/>verify_scene 物理裁判 +<br/>childDefects 新灾拦截"]
        DIST["⑤ RSI 技能蒸馏官<br/>AST 坐标/算式泛化 +<br/>3 未见种子零碰撞认证"]
    end

    M1 --> RSI0
    RSI0 -->|"命中已认证技能（0 LLM）"| R5
    RSI0 -->|"未命中：进入现场规划"| R0
    R0 -->|"ISSUES（有界修订）"| M1
    R0 -->|"VERDICT: PASS"| CELL
    CELL -->|"SENSOR_VERIFIED / EXACT"| R5
    R5 -->|"openObligations != []<br/>带 witness+变量变更"| CELL
    R5 -->|"全部义务闭合 → SOLVED"| DIST
    R5 -->|"未闭合 / OUTCOME_UNKNOWN"| WITHHELD["诚实交付 WITHHELD + 清单"]
    DIST -.->|"冻结技能卡回灌 OBS RAG"| M1
```

### 2.3 六条不可妥协的工程红线（R-1 ～ R-6）

| 红线 | 规则名称 | 核心工程约束 | 源码级强制落点 |
| :---: | :--- | :--- | :--- |
| **R-1** | **跨进程物理隔离** | TS 状态机无网络 I/O、无密钥、无仿真器直连权；Python Host 对称守门（`HostDomainPolicy`），独占模型调用、单根预算与 8 字段权威重绑。 | [`apps/stdio-runtime`](apps/stdio-runtime) ↔ [`agent_host.py`](python/astra_bridge/agent_host.py) |
| **R-2** | **禁宿主机裸执行代码** | 模型 Cell 先过 `RobotCellExecutionGate` AST 静态审计（拦截禁用模块/内省逃逸/越界路径），再在独立子进程 Worker 经受限 `RoboRpcProxy` 执行（30s 硬看门狗）。 | [`cell_gate.py`](python/astra_embodied/cell_gate.py)、[`cell_sandbox.py`](python/astra_embodied/cell_sandbox.py) |
| **R-3** | **禁有状态缓存与重放** | 只读预检/观察可内容寻址缓存；`python_cell` / `verify_scene` / `try_rsi_reuse` 永不缓存，且 `OUTCOME_UNKNOWN` 在 MCP / TS / Host 三层永久锁存禁止重放。 | [`core-effect-gate.ts`](packages/math-gateway/src/core-effect-gate.ts)、[`mcp_server.py`](python/astra_embodied/mcp_server.py) |
| **R-4** | **四级物理证据不越级** | 回执强制携带 `EXACT_KINEMATIC` / `SENSOR_VERIFIED` / `VISUAL_ESTIMATE` / `VLA_HEURISTIC`；VLA 启发式或模型自评恒不可关闭硬物理义务。 | [`backend.py`](python/astra_embodied/backend.py)、[`embodied-plugin.ts`](apps/stdio-runtime/src/plugins/embodied-plugin.ts) |
| **R-5** | **单调修复与诚实交付** | 修复必须绑定物理失败见证与变量变更，并校验 `childDefects` 防引入新碰撞；未闭合任何必选义务时一律交付 `WITHHELD`。 | [`core-repair-gate.ts`](packages/math-audit/src/core-repair-gate.ts)、[`embodied-loop.ts`](apps/stdio-runtime/src/embodied-loop.ts) |
| **R-6** | **双仿真协同与可演进** | 统一 `BackendCapabilityProfile` declarative 声明双臂 ARX-X5 MuJoCo 与单臂 LIBERO Franka 边界，同步提供云端轻量化 Runtime 与免 Key 回放能力。 | [`backend_profiles.py`](python/astra_embodied/backend_profiles.py)、[`backend_factory.py`](python/astra_embodied/backend_factory.py) |

---

## 三、华为云 AgentArts 全链路技术实现

1. **ModelArts MaaS 双模型调度与真实账本**：通过 [`huawei_maas_client.py`](mathagent/huawei_maas_client.py) 接入华为盘古 **`openpangu-2.1-pro`**（主力规划）与 **`deepseek-v4.1-flash-1017`**（轻量对照），按模型协议精准发送 `chat_template_kwargs`（`thinking=False` / `enable_thinking=False`）关闭冗余隐藏思考，单轮延时降至 `0.7–1.7s`；持续读取流式响应至 `[DONE]` 消费尾帧 `usage`，杜绝估算 Token 虚报。
2. **AgentArts MCP Gateway（`streamableHttp`）7 项冻结工具**：以 [`embodied-assets.json`](python/astra_embodied/resources/embodied-assets.json) 为唯一事实源（SSOT + SHA-256 摘要锁），确定性生成 TS/Python 双端清单（[`build_embodied_assets.py`](scripts/build_embodied_assets.py)），暴露无状态 JSON-RPC 工具：
   - `embodied_observe`（步内缓存 · `SENSOR_VERIFIED`）
   - `embodied_kinematic_precheck`（内容寻址缓存 · ARX-X5 6-DOF IK / Franka 工作区包络 · `EXACT_KINEMATIC`）
   - `embodied_python_cell`（禁缓存 · 隔离进程沙箱 + 真实 `tcp` / `holding` / `operations[]` 传感器回执）
   - `embodied_verify_scene`（禁缓存 · 7 项物理义务权威裁决）
   - `embodied_distill_skill`（禁缓存 · AST 审计 + 3 种子零碰撞回归）
   - `embodied_try_rsi_reuse`（禁缓存 · 规划前同 Tier 认证技能隔离复用）
   - `zygos_math_asset`（确定性只读 · 与数学域共享 `solve_linear` / `is_prime` / `parity` 精确算子）
3. **企业级 OBS RAG 知识库与 RSI 回灌**：[`rag_corpus_builder.py`](python/astra_agentarts/rag_corpus_builder.py) 将机器人运动学可达边界、夹爪开合度-物宽标定、遮挡处理与安全规程按**“适用条件 / 标准操作规程 / 典型误用负例 / 验证边界”**四段式切片并附 6 维标签，导入华为云 OBS 后开启混合检索 + Re-rank。详细手册见 [`docs/embodied/RAG_CORPUS_GUIDE.md`](docs/embodied/RAG_CORPUS_GUIDE.md)。
4. **AgentArts Studio 与高代码托管**：支持可视化 5-Agent 编排及 `AgentArtsRuntimeApp`（`/invocations`、`deploy/Dockerfile.*` 含 Node 20 运行时），配合 [`apps/web-demo`](apps/web-demo) 与 Starlette BFF（[`python/astra_web`](python/astra_web)）提供直观过程可观测驾驶舱。

---

## 四、四大真双核活体物理场景实证与 15s 演示视频

以下 **4 大代表性场景** 全部在 Linux 服务器（MuJoCo `3.17.0` + PyRUA-Lean × RPent/LIBERO-PRO `3.3.0` + OSMesa）经真实 `ReasoningAgent(engine="ts", domain="embodied")` 主路径实跑得出 **`SOLVED (PERFORMED)`**，无一例固定脚本冒充大模型，且均已通过无模型重放二次验证物理裁判 `solved=true`，导出 **15.0s（300 帧 / 20 fps · H.264）** 双版本高清视频：

### 场景 1：ARX-X5 双臂 MuJoCo · `solve_equation` 数理具身混合求解（Seed=0）
- **核心看点**：大模型在同一 TS 控制面内先调 `embodied.math_asset`（`solve_linear`）精确解出 `7 + ? = 12 → digit 5`，再经 R0 会审与 6 段原子 Python Cell 完成高空安全抓放与双臂归位（含 1 次真实空抓自恢复）。
- **实测结果**：DeepSeek-V4.1-Flash · `23` 次调用 · `88,879` 真实 Tokens · `6` Cell · `68.145s` · **`SOLVED (PERFORMED)`**。
- **实证附件**：[分屏治理 HUD 版 15s MP4](var/astra/embodied_live/deepseek_target_grounded_s0/mujoco_solve_equation_s0_hud_demo.mp4) ｜ [纯净 1024×1024 版 15s MP4](var/astra/embodied_live/deepseek_target_grounded_s0/mujoco_solve_equation_s0_raw_1024.mp4) ｜ [完整轨迹 JSON](var/astra/embodied_live/deepseek_target_grounded_s0/dual_mujoco_solve_equation_s0.json)

![场景 1 实证展板](docs/embodied/assets/scene1_showcase.png)

---

### 场景 2：PyRUA-Lean × LIBERO 单臂 Franka · `libero_object_swap:task1` 精准入篮（Seed=0）
- **核心看点**：彻底取代早期受控脚本，由 **华为盘古 `openpangu-2.1-pro`** 经 `R0` 有界修订（`1` 轮）后现场驱动 9 个原子 Cell，在轻量活体渲染（`256×256`，单段 `3.3–6.2s` 严守 30s 看门狗）下完成 `<=0.44m` 自动双段接近、质心抓取、高出篮沿（`z+0.16m`）释放入篮，并经 `1024×1024` 原生高清重放物理裁判验证。
- **实测结果**：`openpangu-2.1-pro` · `21` 次调用 · `74,084` Tokens · `9` Cell · `183.025s` · **`SOLVED (PERFORMED)`**。
- **实证附件**：[分屏治理 HUD 版 15s MP4](var/astra/embodied_live/pangu_libero_auto2_v2_s0/libero_libero_object_swap_task1_s0_hud_demo.mp4) ｜ [纯净 1024×1024 版 15s MP4](var/astra/embodied_live/pangu_libero_auto2_v2_s0/libero_libero_object_swap_task1_s0_raw_1024.mp4) ｜ [完整轨迹 JSON](var/astra/embodied_live/pangu_libero_auto2_v2_s0/dual_libero_libero_object_swap_task1_s0.json)

![场景 2 实证展板](docs/embodied/assets/scene2_showcase.png)

---

### 场景 3：LIBERO 单臂 Franka · `libero_goal:task6` 跨套件一把过入碗（Seed=0）
- **核心看点**：先经 0-Token 离线物理探针筛选真实可达的 `libero_goal:task6`（将奶油芝士放入碗中），随后盘古模型 **首次正式活体即一把通过**，仅用 5 个 Cell 闭合全部必选义务，证明 `BackendCapabilityProfile` 与共享 TS 治理核具备跨套件通用性（非单任务特调）。
- **实测结果**：`openpangu-2.1-pro` · `20` 次调用 · `62,352` Tokens · `5` Cell · `159.806s` · **`SOLVED (PERFORMED)`**。
- **实证附件**：[分屏治理 HUD 版 15s MP4](var/astra/embodied_live/pangu_libero_goal_task6_v1_s0/libero_libero_goal_task6_s0_hud_demo.mp4) ｜ [纯净 1024×1024 版 15s MP4](var/astra/embodied_live/pangu_libero_goal_task6_v1_s0/libero_libero_goal_task6_s0_raw_1024.mp4) ｜ [完整轨迹 JSON](var/astra/embodied_live/pangu_libero_goal_task6_v1_s0/dual_libero_libero_goal_task6_s0.json)

![场景 3 实证展板](docs/embodied/assets/scene3_showcase.png)

---

### 场景 4：ARX-X5 双臂 MuJoCo · AST 参数化 RSI 零 LLM 极速复用（未见 Seed=42）
- **核心看点**：将场景 1 真实活体轨迹经 [`rsi_distiller.py`](python/astra_embodied/rsi_distiller.py) 做通用 AST 参数化（静态坐标还原为动态 `robo.locate()` 偏移、方程答案改为运行时解析 `robo.task` 算式），通过 Tier-2 MuJoCo **3 个未见随机种子（`101/202/303`）3/3 零碰撞严格认证** 后生成冻结技能 [`solve_equation_recorded_rsi.py`](python/astra_embodied/rsi_skills/solve_equation_recorded_rsi.py)。在全新布局 **`seed=42`（目标变为 `digit 4`）** 上直接命中复用：**零大模型调用、零 Token** 秒级闭合！
- **实测结果**：`0` 次模型调用（降 `100%`） · `0` Tokens（降 `100%`） · **`2.975s`**（较场景 1 提速 **`22.9×`**） · 目标 `digit 4` 放置偏差 **`3.71 mm`** · **`SOLVED (PERFORMED)`**。
- **实证附件**：[分屏治理 HUD 版 15s MP4](var/astra/embodied_live/scene4_rsi_seed42/mujoco_solve_equation_s42_hud_demo.mp4) ｜ [纯净 1024×1024 版 15s MP4](var/astra/embodied_live/scene4_rsi_seed42/mujoco_solve_equation_s42_raw_1024.mp4) ｜ [完整轨迹 JSON](var/astra/embodied_live/scene4_rsi_seed42/dual_mujoco_solve_equation_s42.json)

![场景 4 实证展板](docs/embodied/assets/scene4_showcase.png)

---

## 五、可量化最终效果指标与评测口径

> 以下所有数据均严格区分 **大模型真物理活体 / 受控策略配对消融 / 离线自动化门禁**，双模型、双仿真分表披露，绝不混报。

### 5.1 四大场景真双核活体实测总表（Tier-2 刚体物理）

| 场景 / 物理后端 | 驱动模型 / 技能 | 状态 | 逻辑调用 | 真实 Tokens | Cell 数 / 耗时 | 核心证据与关键结论 |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| 场景 1：ARX-X5 MuJoCo `solve_equation` (`s=0`) | `deepseek-v4.1-flash-1017` | **SOLVED** | 23 | 88,879 | 6 Cell / 68.145s | 数理精确算子 + 双臂抓放同核闭环 |
| 场景 2：LIBERO Franka `object_swap:task1` (`s=0`) | `openpangu-2.1-pro` | **SOLVED** | 21 | 74,084 | 9 Cell / 183.025s | R0 修订 1 轮，自动双段 + 高出篮沿释放 |
| 场景 3：LIBERO Franka `libero_goal:task6` (`s=0`) | `openpangu-2.1-pro` | **SOLVED** | 20 | 62,352 | 5 Cell / 159.806s | 跨套件首次正式活体一把通过 |
| 场景 4：ARX-X5 MuJoCo RSI 复用 (`Seed=42`) | 冻结技能（0 LLM） | **SOLVED** | **0（-100%）** | **0（-100%）** | 1 复用 / **2.975s** | 3/3 零碰撞认证·误差 **3.71 mm**·提速 **22.9×** |

### 5.2 同种子严格配对消融对比（Tier-1 CPU 受控策略基准，`pairing.valid=true`）

产物见 [`embodied_summary.json`](python/astra_web/ablation_data/embodied_summary.json)（3 任务 × 6 配置）：

| 配置名称 | 成功率 | 平均规划调用 | 平均视觉回传帧 | 漏复位故障 | 核心结论 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `Baseline-ToolCalling` | 0/3 (`WITHHELD`) | 25.0 | 24.0 | 0 | 一步一调 + 全图回传导致预算耗尽 |
| `Ablation-NoDAG` | 3/3* | 8.0 | 0.0 | **3/3 漏复位** | 缺少 M1 义务 DAG 约束导致遗漏归位安全项 |
| **智构完整版**（`Zygos-Embodied-Full`） | **3/3 (`SOLVED`)** | **9.0（降 64%）** | **0.0（按需）** | **0/3 零漏项** | 代码化 Cell + 义务 DAG 兼顾效率与安全零漏项 |
| **智构蒸馏版**（`Zygos-RSI-Distilled`） | **3/3 (`SOLVED`)** | **3.0（2/3 零调用）** | **0.0** | **0/3 零漏项** | 已认证技能直接跳过规划器毫秒级复用 |

### 5.3 工程质量与自动化测试门禁（Commit `76a0570` 实测）

- **TypeScript 控制面与共享内核**：**658 / 658** 全绿；**5,281 行数学主循环与 v1.4 schema 0 改动**；
- **Python 具身与双核联合测试**：**104 / 104** 全绿（含 Host↔Node v1.5 集成、SSOT 冻结、画像分流、AST 参数化 RSI、视频重放）；
- **RPent LIBERO 单元回归**：**12 / 12** 全绿；**发布清单校验**（`BUILD_MANIFEST.json`）：`VERIFY_OK`；
- **黄金基准套件**（[`golden_summary.json`](python/astra_web/golden_benchmark/golden_summary.json)）：Tier-1 CPU **18 / 18 SOLVED**；Tier-2 MuJoCo **11 / 18 SOLVED**（诚实记录刚体动力学与运动学可达边界，不隐瞒失败）。

---

## 六、快速开始与复现指南

### 6.1 统一双核入口调用示例

```python
import user_agent
from mathagent.huawei_maas_client import create_maas_client_from_env

client = create_maas_client_from_env()  # 读取环境变量 MODEL_API_KEY / MODEL_NAME / MODEL_URL
agent = user_agent.ReasoningAgent(
    client=client,
    engine="ts",
    domain="embodied",
    backend="mujoco",          # 支持热插拔切换: "mujoco" | "libero" | "cpu"
    task_family="solve_equation",
    seed=0,
    max_cells=16,
    problem_seconds=600,
)
result = agent.solve("Solve the equation and place the answer digit block in the slot.")
print(result["runStatus"], result["metrics"])
```

### 6.2 构建、门禁检验、实跑与 Web 驾驶舱启动

```bash
# 1. 构建 TypeScript 控制面并校验具身 SSOT 资产与发布清单
npx pnpm@10.18.0 install --frozen-lockfile
node node_modules/typescript/bin/tsc -b
python scripts/check_embodied_assets_frozen.py
python scripts/build_release_manifest.py --verify release/BUILD_MANIFEST.json

# 2. 运行离线门禁测试（TS 全量 + Python 具身/协议/发布）
npm run test:ts
python -m pytest -q tests/embodied tests/bridge/test_maas_agent_client.py tests/release

# 3. 启动双核活体实跑并合成 15s 双版本视频（需配置临时 MODEL_* 环境变量，切勿硬编码密钥）
python scripts/run_dual_kernel_live.py --backend mujoco --task-family solve_equation --seed 0 --verify-rsi-reuse --export-video

# 4. 启动本地 Web 驾驶舱（免 Key 回放 + 消融看板 + 1024×1024 帧视口）
python -m uvicorn python.astra_web.app:app --port 8000
```

---

## 七、目录导览、文档索引与开源合规声明

### 7.1 核心目录与专项文档

| 模块 / 文档 | 说明 |
| :--- | :--- |
| [`apps/stdio-runtime/src/`](apps/stdio-runtime/src) & [`packages/`](packages) | 共享 TS 治理核（`AgentSession` / `CoreEffectGate` / `CoreR0PanelSession` / `CoreMonotonicRepairGate`）、具身循环与协议 |
| [`python/astra_bridge/`](python/astra_bridge) | Python 受信控制核 `AgentHost`、`HostDomainPolicy`、`EmbodiedHostBridge`、`AgentClient` |
| [`python/astra_embodied/`](python/astra_embodied) | 三后端仿真适配（CPU / ARX-X5 MuJoCo / LIBERO）、7 项 SSOT 资产、隔离沙箱与 AST 参数化 RSI 蒸馏器 |
| [`python/astra_agentarts/`](python/astra_agentarts) & [`python/astra_web/`](python/astra_web) | AgentArts Studio/RAG/Runtime 集成、配对消融器与 Starlette BFF（配合 [`apps/web-demo`](apps/web-demo)） |
| [`docs/embodied/ARCHITECTURE_EMBODIED.md`](docs/embodied/ARCHITECTURE_EMBODIED.md) | 具身双核架构详细设计说明书 |
| [`docs/embodied/INTERFACE_CONTRACT_V15.md`](docs/embodied/INTERFACE_CONTRACT_V15.md) | JSON-RPC v1.5 具身扩展协议契约 |
| [`docs/embodied/MCP_TOOLS_SPEC.md`](docs/embodied/MCP_TOOLS_SPEC.md) | 7 项具身/数理 MCP 工具接口、缓存策略与闭集错误码 |
| [`docs/embodied/RAG_CORPUS_GUIDE.md`](docs/embodied/RAG_CORPUS_GUIDE.md) | OBS 四段式防误用知识库切片与混合检索指南 |
| [`docs/embodied/COMMUNITY_POST_DRAFT.md`](docs/embodied/COMMUNITY_POST_DRAFT.md) | 华为云开发者社区作品分享帖文稿 |
| [`docs/embodied/BASELINE_PROVENANCE.md`](docs/embodied/BASELINE_PROVENANCE.md) & [`ARCHITECTURE.md`](ARCHITECTURE.md) | 原数学主线演进溯源与双核整体架构文档 |

### 7.2 第三方开源致谢与合规声明

本仓具身执行层借鉴并二次改造了北京大学 DAGroup 开源项目 [**PyRUA-Lean**](https://github.com/DAGroup-PKU/PyRUA-Lean)（Apache License 2.0）及 [**RLinf/RPent**](https://github.com/RLinf/RPent) LIBERO 仿真宿主生态，全部借鉴文件清单与版权保留说明详见 [`python/astra_embodied/NOTICE`](python/astra_embodied/NOTICE)。

针对外部仿真宿主 `RLinf/RPent`（上游基准 `886b3b27`）的 LIBERO 轻量/高清双渲染配置补丁统一收归本仓管理，复现应用命令：

```bash
git -C ../RPent apply ../astra-refactored/third_party/patches/rpent-libero-render-profiles.patch
```

天轭（Zygos）双核分权隔离治理、智构（Zygote）具身控制扩展、TS 共享原语（M1/R0/R-5 门禁/SHA-256 哈希链）、双层隔离沙箱、AST 参数化零调用 RSI 蒸馏及与华为云 AgentArts 的工程化融合均为本团队自研实现。
