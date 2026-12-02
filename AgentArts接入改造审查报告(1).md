# AgentArts 具身接入改造审查报告

审查日期：2026-12-02  
审查对象：`3294682143-gif/astra-refactored` 分支 `feat/embodied-agentarts-v1`  
审查提交：`21fbb987f4ee92b27510ca710d65d2ceaaadc2b2`  
参照材料：赛题二分阶段执行蓝图、`使用说明.md`、`操作日志-AgentArts对接与Unsolved修复.md`、最新《融合工作日志.md》

## 总体结论

**结论：部分符合，具身执行与离线治理原型完成度较高，但接入现有 Astra AgentLoop 和 AgentArts 平台的关键连接尚未闭合，当前不应按蓝图宣告 Phase 3/5/6 全部验收。**

分支实现了 Tier 1 CPU 仿真、Cell 沙箱、MCP 工具服务、具身义务与 R0 逻辑、RSI 蒸馏、受控策略消融，以及 MaaS 实验脚本。这些大体遵循了蓝图的安全方向，日志也诚实记录了模型规划未能通过三方 R0、最终 `WITHHELD` 的结果。

主要问题是这些新能力仍以独立原型为主：原有正式入口仍指向数学 AgentArts 应用，TS 具身循环没有接入现有 `agent-loop`，Python Host 仍停留在 v1.4 协议，具身 Runtime、前端组件和云端 Studio/Gateway/RAG 也没有形成可验证的端到端链路。此外，R0 解析存在非结构化回复放行的 fail-open 风险，应先修复再考虑任何真实物理执行。

## 已按计划落地的部分

- `python/astra_embodied/` 已包含运动学、纯 NumPy Tier 1 仿真、隔离 Cell Worker、AST 门禁、MCP 工具服务、RSI 技能及四份安全知识手册。使用 NumPy 运动学级仿真替代 PyBullet 的原因已在日志中说明；它适合作为轻量演示后端，但不能当作 PyBullet/MuJoCo 或真机验证的等价结果。
- TS 侧新增 v1.5 DTO、有限浮点版本分流、具身事件哈希链、工具级禁缓存，以及具身义务/R0/闭合/单调修复逻辑。`p3-gate.ts` 对 `cacheable=false` 跳过缓存，和“有状态动作不得缓存、未知结果不得重放”的设计一致。
- AgentArts 侧有 MaaS 客户端、具身执行器、Runtime 入口、RAG 语料导出器、评估指标导出器和 MCP 清单；分支日志记载 MaaS 连通检查成功，并记录了真实模型实验中发现的计划缺陷及最终 `WITHHELD`。
- 消融结果明确标为 Tier 1 上的受控策略实验（no live LLM），`pairing.valid=true`。这是有效的机制对照，不应表述为 AgentArts 在线评测或真实模型性能基准。

## 阻塞验收的未到位项

### P0：R0 对无法解析的非空回复默认放行

`python/astra_agentarts/embodied_executor.py:81-92` 在回复首行既不是 `VERDICT: PASS` 也不是 `VERDICT: ISSUES` 时，会以“首行不含 ISSUES”为由返回 `PASS`。例如模型输出普通解释、拒绝格式或意外文本，可能被判为通过。该行为与蓝图的 fail-closed 安全会审、以及日志所述“空/不可审回复不放行”不一致。

**建议：** 只接受完整匹配的结构化 `VERDICT: PASS`；明确的 `VERDICT: ISSUES` 才进入修订/拒绝，其余格式一律视为 `ISSUES`/不可审。补充空回复、任意自然语言、大小写/前缀污染、首行 PASS 后附加文本等单测。该项关闭前不要连接真实机械臂或把安全会审通过作为生产条件。

### P1：v1.5 TS 协议与 Python Host 不兼容，RPC 未进入现有 Host

TS `packages/protocol/src/agent-host.ts` 定义了 `1.5-embodied-agentarts` 和五个 `embodied.*` 方法；Python `python/astra_bridge/agent_protocol.py:47-49,217-220` 只识别 v1.3/v1.4，`python/astra_bridge/agent_host.py` 也没有具身 RPC 分发。新增的 `embodied_host_bridge.py` 只在测试中直接调用，未被现有 Host 接入。

同时，`apps/stdio-runtime/src/embodied-loop.ts` 导出独立循环，但 `apps/stdio-runtime/src/agent-loop.ts` 没有域分流或调用该循环；现有正式入口因此不会通过这个新具身循环。当前代码证明了独立模块行为，不能证明 TS → Python Host → 具身工具的跨进程链路已打通。

**建议：** 在 Python 协议校验器和 Host 中实现并测试 v1.5 manifest、方向表、参数校验、权威身份重绑及具身 RPC 分发；将域路由接入正式 AgentLoop（或明确采用独立 AgentArts 入口并完成正式部署、权限和治理边界验收）。至少增加真实 Host—TS 双端协议集成测试，覆盖成功调用、拒绝未知方法、断连锁死和禁止重放。

### P1：AgentArts 实际部署入口仍是数学应用，具身 Runtime 未被配置调用

仓库 `.agentarts_config.yaml:4-6` 指定 `agent_name: zygos-math`、`entrypoint: app:app`。根目录 `app.py` 使用的是原有 `ReasoningAgent → Python Host → Node TS AgentLoop` 数学链路；新增的 `python/astra_agentarts/runtime_app.py` 是另一套 Python 执行入口，但没有被部署配置引用，也没有通过现有 `app.py` 的请求路由调用。因而当前配置下 AgentArts invoke 不会进入具身流程。

`runtime_app.py:27-55` 直接创建 Python `EmbodiedExecutor` 与仿真/MCP service，而不是经由现有 Python Host 和 TS AgentLoop。该架构可以作为独立执行器原型，但与“在原有 Agent 框架机制上增量接入”的蓝图目标有偏离；必须明确并验收身份、预算、权限和事件链等治理责任如何继承。

**建议：** 选择并落实唯一的正式入口：将具身任务从既有 `app.py`/AgentArts 请求路由送入受信 Host 与 v1.5 TS 控制面，或将独立 Runtime 明确配置为参赛部署入口并提供对应端到端证据。当前不能把 SDK 装饰器和本地 fake-planner 单测等同于云端 Runtime 部署完成。

### P1：提交的 AgentArts 配置与日志所述 cloud 档预算冲突

`.agentarts_config.yaml:20-36` 固定写入 `MAX_MODEL_CALLS=200`、`MAX_WORK_UNITS=64`、`MAX_REVIEWS=2`、`MAX_REPAIRS=3`、`MAX_CONSENSUS=8`、`MAX_R0=1`、`PROBLEM_SECONDS=1200`；这与 `app.py:53-64` 的 cloud-safe 默认值及最新对接日志中记载的 cloud 档（48/12/1/1/2、R0=0、600 秒）不一致。由于 `app.py:141-143` 会用环境变量覆盖 profile 默认值，显式注入的值会生效，存在重新触发 AgentArts 同步调用超时/524 的风险。

**建议：** 将部署清单与实际运行档统一；若默认面向同步 AgentArts invoke，则使用 cloud 档值并明确设置 `ASTRA_PROFILE=cloud`。部署后记录 Runtime 的有效 profile，再用 `17×19` 和较难任务各做一次回归，确认 Unsolved 修复没有被部署配置抵消。

### P1：驾驶舱组件已新增，但未挂到产品页面

`RobotViewportPanel.tsx`、`PythonCellConsole.tsx` 已存在，但 `WorkspacePage.tsx` 没有导入或渲染它们。分支相对基线也没有修改 `WorkspacePage.tsx`、`BatchPage.tsx`、`AssetsPage.tsx`；没有把新视口、Cell 控制台、消融卡片和技能/RAG 资产中心接进页面。因此日志所称“驾驶舱组件与帧接口”只完成了组件/接口文件，尚未完成蓝图要求的可用驾驶舱集成。

**建议：** 将组件接入 Workspace 并用真实具身事件驱动视图；把消融记录挂入 Batch、技能与语料资产挂入 Assets，再跑前端构建与浏览器冒烟。单独存在组件文件不应作为 Phase 5 完成证据。

### P1：18 个黄金任务与 AgentArts 平台验收未完成

蓝图要求 3 场景 × 18 个实例；仓库没有 `datasets/embodied_benchmark_v1.jsonl`。现有消融产物虽有 18 行，但实际是 3 个 task/seed（`stack-s0`、`stack-s1`、`align-s3`）分别跑 6 种配置，不等于 18 个黄金任务。仿真初始化器也只覆盖日志中列出的代表任务，`insert_peg_slot`、`organize_table`、`count_and_sort` 仍在后续事项中。

RAG 构建器目前生成本地 `slices.jsonl`，OBS 上传是可选且缺凭据时明确跳过；评估导出器是本地指标计算。仓库日志将 Studio 5-Agent、MCP Gateway 注册、云端 RAG/Re-rank、Runtime 部署和 AgentArts 控制台评测标为待办。故尚无证据证明平台级流程已完成。

**建议：** 补齐并校验 18 题数据集；将三代表任务的受控消融与真实 AgentArts 评测分开呈现；完成云端 RAG、MCP Gateway、Studio、Runtime 与评估控制台验收，并保存可复核的运行记录/截图。

### P2：离线双保险与交付物仍是计划/草稿

蓝图要求 `run_demo.py`、一键启动脚本、三份 L2/L3 离线运行档案、Docker Compose 部署和可访问的云端 Demo。分支缺少 `run_demo.py`、`deploy/` 和 18 题数据集；日志把离线档案列为后续事项。社区分享帖目前是草稿，演示视频、正式社区发布及平台评估截图尚未完成。它们不影响代码原型测试，但不能算最终参赛交付闭环。

### P2：基线谱系与独立复验需要补证

`使用说明.md` 标明原数学提交版本 `7d4dfb5`；当前分支日志说明从 ZIP 快照 `478bc0f` 建立基线，不能仅凭提交祖先关系直接证明它基于原有最新稳定分支演进。日志记载数学 576 项、TS 总计 601 项和具身 Python 74 项通过，这是正面证据；但本次审查副本没有 `node_modules`，无法复跑 TS 构建/用例。本次 Python 复验出现 `F/E` 标记且未在限定时间内结束，未取得完整 pytest 摘要，因此没有独立确认日志所记 74/74。

**建议：** 提供从原始 v15 基线到本分支的可复核 diff/基线 manifest，并在干净、依赖齐全的环境重跑记录中的命令，保存完整退出码和测试报告。未获得完整测试摘要前，不把日志历史结果当成本次审查复验结果。

## 建议的关闭顺序

1. 修复 R0 fail-open，并加入异常输出 fail-closed 测试。
2. 冻结唯一正式架构，补齐 TS v1.5 ↔ Python Host 协议与 AgentArts 请求入口的端到端集成。
3. 统一 `.agentarts_config.yaml` 与 cloud/full 预算，并验证实际部署的有效配置。
4. 将驾驶舱组件和消融/资产页面真正接入，再做浏览器验收。
5. 补齐 18 题数据集和平台控制台证据；最后完成离线回放、视频、社区发布等交付项。

## 审查判定

当前分支可以评价为：**可信具身执行的离线原型与实验框架已形成；现有数学 AgentArts 链路保留；但具身能力尚未贯通到既有 Host/AgentLoop 和实际 AgentArts 部署，安全解析、配置一致性、驾驶舱集成及平台验收仍有阻塞项。** 在这些问题关闭前，建议把状态标为“原型可评审 / 平台集成待验收”，而不是“AgentArts 全链路接入完成”。
