# AgentArts 具身接入改造复审报告（整改后）

复审日期：2026-12-02  
审查分支：`feat/embodied-agentarts-v1`  
复审提交：`923039ba8f38dfd575929099243e820c6b4db2a5`  
整改提交：`f344818`（其后 `f1ac5ed`、`923039b` 更新了日志与仓库规则）  
参照材料：上一版《AgentArts接入改造审查报告.md》、用户提供的最新《融合工作日志(2).md》、分支内《审查整改操作日志.md》、赛题二融合蓝图、AgentArts 对接与 Unsolved 修复日志

## 复审结论

**上次报告中的多项具体问题已整改，具身离线原型和前端展示也明显补齐；但最关键的“现有 TS AgentLoop ↔ Python Host v1.5 具身 RPC”链路仍没有接通，且新增的 v1.5 协议路径不能承载机械臂坐标小数。当前结论仍为“部分通过，平台端到端接入待验收”，不能据此宣称原有智能体框架已完成具身融合。**

R0 fail-closed、cloud 预算、18 条任务数据集、任务族初始化器、组件挂载、离线回放等整改有代码和测试支撑。剩余问题集中在正式执行路径：`runAgentLoopWithDomain` 仍未接入正式 Node `AgentHostFlow`；Node 入口仍只加载/接受 v1.4 manifest；Python Host 运行时默认也加载 v1.4；Python 严格帧解析只给 v1.4 放行有限小数，而具身预检必须发送 XYZ 浮点。与此同时，Python 对外入口将请求直接送入具身执行器，绕开上述 TS/Host 链路。因此目前看到的是多套局部实现，而不是已贯通的跨进程融合机制。

## 上次审查项复核

| 上次问题 | 本次复核 | 证据与结论 |
|---|---|---|
| R0 非结构化回复 fail-open | 已修复 | `_r0_verdict` 仅当首行完整等于 `VERDICT: PASS` 才放行，其余均返回 `ISSUES`。新增 fail-closed 测试。本次直接检查空回复、格式污染等边界符合预期。 |
| Python 协议与 Host 不识别 v1.5 | 部分修复 | `agent_protocol.py` 增加 v1.5 方法白名单/manifest 校验，`AgentHost` 有具身 RPC handler；但活动运行时仍从 `agent_runtime.py` 的 `load_manifest()` 加载默认 v1.4，且 Node 侧活动入口也只认 v1.4，故新增 Host 分发尚未进入正式运行通路。 |
| AgentArts 正式入口未路由具身请求 | 请求路由已加，架构链路仍未闭合 | `app.py` 现在按 `domain=embodied` 或 `task_family` 调 `_solve_embodied`，数学请求仍走既有 TS 数学链路；但具身请求直接实例化 Python `EmbodiedExecutor`，实际没有通过现有 TS AgentLoop/Python AgentHost 的 v1.5 通道。 |
| AgentArts cloud 档预算冲突 | 已修复 | `.agentarts_config.yaml` 与 `app.py` cloud 档一致，R0=0、600 秒等配置已写入。 |
| 驾驶舱组件未挂载 | 已基本修复 | Workspace 引入视口/Cell 控制台及事件投影；Batch、Assets 增加具身卡片和接口。前端完整构建本次未能独立复跑，见验证限制。 |
| 18 题及任务族未覆盖 | 数据定义已补齐；全量场景验收仍有限 | 仓库有 18 条唯一 `task_id`，覆盖 6 个 `task_family`。本次复核的任务族端到端测试只覆盖新增 3 族各 1 个代表种子，不能替代 18 实例全量运行结果。 |
| 离线双保险不完整 | 离线档案/回放已补；Docker Compose 未入库 | `run_demo.py` 可校验 3 个离线档案哈希链。本次执行成功。`deploy/` 仅有 `README.md`，`deploy/docker-compose.yml` 不存在；日志也承认创建受阻，所以部署编排仍未交付。 |
| 基线谱系与测试复验不足 | 证据文档已补；本次独立复验仍不完整 | 新增 `BASELINE_PROVENANCE.md` 和历史复验数据，但本次审查无法复跑 TS/前端：仓库副本无 `node_modules`。 |

## 仍需关闭的关键问题

### P0：v1.5 具身小数帧会被 Python Host 严格解析器拒绝

`python/astra_bridge/p0_protocol.py` 的 `parse_frame()` 仅在协议版本为 `1.4-unified-math-assets` 时启用有限浮点解析；v1.5 被当成禁止浮点的协议。复审时以 `load_v15_manifest()` 构造真实 `embodied.kinematic_precheck` 帧并调用该解析器：`target_xyz=[0.1,0.2,0.805]` 得到 `FLOAT_TOKEN`，只有整数坐标才被接受。

具身空间坐标及图像/运动状态本来就需要小数，这会使真正的 v1.5 Node→Host 运动学预检请求在抵达 `AgentHost.on_embodied()` 之前失败，直接阻断核心链路。

**整改要求：** 依据 manifest 版本或显式协议策略，为 v1.5 开放有限浮点，同时继续拒绝 NaN/Infinity；补 Python `parse_frame()` 的 v1.5 有限浮点正向测试、非有限值拒绝测试，以及包含真实预检坐标的 Node↔Python 管道集成测试。

### P1：`runAgentLoopWithDomain` 仍是未被正式执行路径调用的独立模块

`apps/stdio-runtime/src/agent-domain-router.ts` 新增了 `runAgentLoopWithDomain`，其单测验证直接调用该导出函数时可按 domain 分流。但正式执行入口 `apps/stdio-runtime/src/agent-host-flow.ts` 仍导入并直接调用 `runAgentLoop()`；仓库中没有生产代码调用 `runAgentLoopWithDomain`。域路由测试证明模块自身工作，不证明运行时会经过它。

**整改要求：** 将正式 Host Flow 改为调用域路由，并让 Host Flow 按 v1.5 manifest 产生具身 ports/RPC；或明确取消 TS 控制面目标，重新定稿独立 Python Runtime 架构及其如何保留原 Host 的身份、截止时间、预算、审计链和未知结果责任。两条路径需选定一条并提供端到端证据。

### P1：Node AgentHostFlow 与启动器仍拒绝/不加载 v1.5

新增的 Python v1.5 manifest 并没有在 Node 正式入口中配套启用。`apps/stdio-runtime/src/agent-host-main.ts` 注释与 `loadManifest()` 仍固定加载 `agent-host-v14.schema.json` 并严格要求 v1.4；`AgentHostFlow` 构造函数也仅接受 v1.3/v1.4 类型和版本。其 pending 回调枚举没有具身方法，也未实现 embodied ports。Python `agent_runtime.py` 当前调用默认 `load_manifest()`，同样会启动 v1.4。

因此，虽然 Python `AgentHost` 的局部 handler 和 v1.5 manifest 单测存在，真实 AgentHostFlow 启动时双方不会协商/使用这些方法；这属于协议两端未一起接线。

**整改要求：** Node 和 Python 两端增加明确的 v1.5 运行配置/manifest 选择；AgentHostFlow 的 manifest 类型、回调状态机、域路由和 Host 请求集合保持一致。新增从真实启动入口出发的集成测试，验证初始化、具身浮点预检、Cell 执行、结果回传、断连后的 UNKNOWN 锁定及禁止重放。

### P1：AgentArts 具身路由绕过既有受信 Host 与统一 TS 治理

`app.py::_solve_embodied()` 直接创建 `EmbodiedExecutor`。该路径调用其内部 `ZygosEmbodiedMcpService`，并没有创建原有 `AgentHost`、没有选择 v1.5 manifest，也没有调用 Node `AgentHostFlow`。所以整改日志中“Python Host 桥接 + v1.5 协议语义”的说法超出当前实现证据；`EmbodiedHostBridge` 测试覆盖的是直接桥接类调用，不是正式 app→Host→Node→Host 的通信。

这种独立 Python 执行路径可以作为部署选择，但它偏离蓝图中“保留原有控制机制、Host 独占预算/身份/物理执行、TS 控制面与 Python Host 按冻结契约交互”的集成目标，且需要重新核实 deadline 和预算的一致性。当前 `.agentarts_config.yaml` 的 TS cloud 配额并不自动约束该具身执行器的 `max_cells`、R0 调用轮次或 MaaS 墙钟时间。

**整改要求：** 明确最终架构及责任边界；若采用独立 Python AgentArts executor，需将其正式定位为并行 Runtime，并落实 Host 级总截止时间、模型调用预算、Cell/env-step 预算及事件持久化/哈希链，再通过 AgentArts 部署实测。不能仅凭数学入口仍走 TS 就称具身执行继承了原 TS 治理链。

### P1：18 条黄金数据集尚未证明 18 个实例均可执行

当前确有 18 条数据，含六类任务族；但新增 `test_sim_families.py` 对 `insert_peg_slot`、`organize_table`、`count_and_sort` 各验证一个固定种子。现有离线档案仅有 `stack_blocks`、`align_blocks`、`solve_equation` 三个代表运行。蓝图的 DoD 是标杆任务集与黄金集验收，日志目前证明了数据集完整性和三个新增族各自的代表用例，不等于 18 条全部通过权威裁判。

**整改要求：** 写一个数据集驱动的 18 题运行/判定命令，逐题记录 seed、任务状态、未闭合义务、碰撞/连带伤害和 home 结果；输出逐题报告与汇总，区分 `SOLVED` 与安全 `WITHHELD`，不以存在数据行或族级代表用例替代验收。

### P2：Compose 部署文件缺失，云端控制台验收仍未完成

整改记录称部署目录补齐，但最新提交中 `deploy/` 只有 `README.md`，README 引用了 `deploy/docker-compose.yml`，该文件不存在。操作日志说明创建曾被工具故障阻断，应按未完成处理。AgentArts Studio 5-Agent、MCP Gateway、OBS/RAG/Re-rank、真实具身 Runtime 和控制台评估截图仍被最新操作日志列在未关闭项中。

**整改要求：** 提交可用 Compose 文件或删除不可执行命令并标清手动部署步骤；完成控制台实际配置和端到端运行留证后，再将 Phase 3/5 标记验收。

## 本次验证结果

- 本次获取的远端最新提交为 `923039b`；原审查副本的 `.git` 为只读，无法原地 `git pull`。为保证审核远端最新内容，复审从该提交导出源码快照检查，未改动远端仓库。
- 定向 Python 回归：
  `python -m pytest -q tests/embodied/test_r0_fail_closed.py tests/embodied/test_host_v15_integration.py tests/embodied/test_app_embodied_route.py tests/embodied/test_embodied_endpoints.py tests/embodied/test_offline_replays.py tests/embodied/test_sim_families.py --tb=short`  
  **23 passed**，出现 2 条依赖/语法警告。
- `python run_demo.py`：**退出码 0**；三份离线档案均显示 `SOLVED` 且 SHA-256 链校验通过。
- 数据集结构检查：**18 行、18 个唯一 ID、6 个任务族**。
- v1.5 小数帧探针：`target_xyz=[0.1,0.2,0.805]` 被拒为 `FLOAT_TOKEN`；该行为与具身通信需要冲突。
- TS 构建复验：未能运行，快照中无 `node_modules`，`tsc` 模块不存在。前端 typecheck/build 的历史成功记录本次未独立复核。
- AgentArts 云端控制台、MCP 真实 TCP、Runtime 部署和 Studio/RAG/Gateway 未在本次执行环境内验证；操作日志也继续标记为待完成。

## 最终判定

本次整改**有效关闭了上次报告中的多个代码与交付项**，尤其是 R0 fail-closed、入口域判定、UI 组件接入、18 条数据集、离线回放。仍有两个直接阻断融合验收的技术缺口：

1. v1.5 在正式 Node AgentHostFlow / Python runtime 中未启用，新增 TS 域路由未被正式流程调用；
2. Python 严格协议解析器会拒绝 v1.5 必需的浮点坐标。

因此建议状态更新为：**离线原型整改完成度较高；真实具身 AgentLoop/Host 融合未完成；AgentArts 平台闭环未验收。** 修复协议和正式路由并通过跨进程端到端测试后，才适合复审主链路；云端平台部署与比赛交付材料仍需单独验收。
