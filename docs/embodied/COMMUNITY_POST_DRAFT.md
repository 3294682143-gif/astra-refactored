# 华为云开发者社区参赛分享帖（成稿）

> 标题：**天轭·智果具身：用 PyRUA 代码化执行 + Zygos 可信治理，在 AgentArts 上打造零幻觉的工业双臂智能体**
> 赛题：华为 ICT 创新赛 · 赛题二（基于 AgentArts 的 Agent 设计和应用）
> 源码：`https://github.com/3294682143-gif/astra-refactored` 分支 `feat/embodied-agentarts-v1`

## 一、为什么做这个作品（场景定义与痛点）

工业精密装配与实验室自动化里，双臂智能体面临三个落地难题：**token 与延迟失控**（一步一调大模型+全量回图）、**物理安全与漏项**（VLM 幻觉误报成功、撞桌、忘记复位）、**缺乏企业级平台闭环**（编排/知识/网关/托管/评估分散）。

我们的答案是把三条技术线深度融合：**PyRUA-Lean 的代码化具身执行**（北大 DAGroup，Apache-2.0）、**天轭 Zygos 的双核可信治理**（自研）、**华为云 AgentArts 的平台能力**（MaaS / MCP Gateway / RAG / Studio / Runtime / 评估）。

## 二、Agent 设计方案（编排思路与工作流架构）

### 四层架构与"运动员—裁判员"跨进程防伪

- **TS 控制面（运动员）**：DomainPlugin 解耦，数学主循环零改动，具身独立主循环跑 M1 义务 DAG → R0 三方安全会审 → 预算内执行 → 单调修复 → M5 严格交付；SessionLog 全程 SHA-256 链式哈希防篡改。
- **Python 受信 Host（裁判员）**：独占模型调用、预算扣减、身份重绑与物理执行门禁；模型生成的 Python Cell 先过 AST 前审，再在**独立子进程沙箱**中经 RoboRpcProxy 执行——Worker 不持有仿真器与凭据。
- **具身执行层**：`robo` 原语 + Tier 1 纯 NumPy 双臂仿真（真实 ARX-X5 FK/IK/碰撞与权威裁判），零 GPU、云端 ARM64 可部署。
- **AgentArts 平台层**：MaaS 多模态规划、MCP Gateway 纳管 6 大具身工具、OBS+RAG 混合检索与 Re-rank、Runtime 托管、三层评估。

### 5-Agent 协同（Studio 编排）

任务契约规划官（M1）→ R0 安全会审团（SCENE_GROUNDING / KINEMATIC_SAFETY / SKILL_MCP_COVERAGE 并行三分支 + 确定性聚合，不通过走契约修订）→ 代码化具身执行官（precheck + 持久化 Cell + on-demand 视觉）→ 物理证据审计与单调修复官（verify_scene 逐项核验，未达标诚实 WITHHELD）→ RSI 技能蒸馏官（成功后沉淀技能回灌 RAG）。

## 三、知识库 / 语料构建方法

- **Zygos 四段式防误用切片**：每个机器人物理手册按「适用条件 / 标准操作规程 / 典型误用负例 / 验证边界」切片，自动标注 6 维物理特征标签，OBS 导入后开启混合检索 + Re-rank，按任务特征召回 Top-3 片段。
- **实证内容**：可达域边界表（pitch≤45 全域 19 关键点可达，高俯仰受腕部限位）、夹爪开合度-物宽公式 `width = 0.0023 + 0.1091 × opening`、遮挡与多实例歧义处理、单调修复与复位规范。
- 脚本 `rag_corpus_builder.py` 一键生成 `slices.jsonl` + SHA-256 语料清单；RSI 技能卡片随成功轨迹自动回灌。

## 四、自定义 Skill 与 MCP Server 说明

- **6 大具身 MCP 工具 + 数理联动**（streamableHttp）：`embodied_observe` / `embodied_kinematic_precheck`（可缓存）/ `embodied_python_cell`（禁缓存）/ `embodied_verify_scene` / `embodied_distill_skill` / `embodied_finish` / `zygos_math_asset`。接口与错误码见 `docs/embodied/MCP_TOOLS_SPEC.md`。
- **双层受控代码沙箱**：AST 前审（禁用模块/内省逃逸/越界路径闭集拒绝码）+ 独立进程代理执行；有状态物理动作禁缓存，断连即 OUTCOME_UNKNOWN 锁死禁重放。
- **RSI 技能自演化**：成功轨迹蒸馏为 `run(robo)` 冻结程序，3 个未见种子回归 ≥2 通过且零碰撞才入库；命中技能时**零 LLM 调用**复用。

## 五、效果评估（严格同种子配对消融）

受控策略消融（Tier 1 CPU 仿真，3 实例 × 6 配置，pairing.valid=true）：

| 配置 | 规划调用 | 图像回传 | 漏复位 |
|------|---------|---------|--------|
| Baseline-ToolCalling | 25 | 25 | 0 |
| Zygos-Embodied-Full | 9 | 0 | 0 |
| Zygos-RSI-Distilled | **0** | 0 | 0 |
| Ablation-NoDAG | 8 | 0 | **3/3** |

结论：代码化 cell 组合 + on-demand 视觉把规划调用与图像回传降到基线的约 1/3；RSI 复用进一步归零；义务 DAG 杜绝了「未复位就报完成」的漏项。产物见 `python/astra_web/ablation_data/`。

## 六、使用文档与操作指引

```bash
# 安装与构建
npx pnpm@10.18.0 install --frozen-lockfile
node node_modules/typescript/bin/tsc -b

# 全部具身离线测试（74 项）
python -m pytest -q tests/embodied

# 生成配对消融产物
python scripts/run_embodied_ablation.py

# MaaS 连通自检（需 MODEL_API_KEY / MODEL_NAME / MODEL_URL）
python scripts/check_maas_connectivity.py

# AgentArts 具身运行时（agentarts-sdk + MODEL_*）
python -m python.astra_agentarts.runtime_app   # POST /invocations {"message":"stack the blocks"}
```

本地驾驶舱：`python -m uvicorn python.astra_web.app:app --port 8000`，具身视口（三视角 + 轨迹 + 碰撞告警）与 Python Cell 控制台（AST 绿标 + 视觉节流徽章）展示完整治理闭环。

## 七、Demo 分镜与答辩 QA 要点

**4 分 30 秒分镜**：痛点对比（Tool-Calling vs 融合）→ AgentArts 平台实景（Studio 5-Agent / RAG / MCP Gateway / Runtime）→ 实时驾驶舱（R0 拦截碰桌并修订、cell 组合节流、滑脱单调修复、双臂复位）→ 数理具身联动（solve_equation：视觉读式 → Zygos 精确求解 → 抓取答案块）→ RSI 零 LLM 复用与消融看板 → 真机迁移展望。

**评委高频 QA**：① 为何必须 AgentArts（MaaS/网关/RAG/托管/评估一体，非自写脚本可替代）；② 代码执行如何安全（AST + 独立进程 + R0 + OUTCOME_UNKNOWN）；③ 仿真到真机（Backend/XPolicyLab 桥接 + 运动学/物理边界声明）；④ 与纯 VLA/Tool-Calling 的优势边界（可核验、省 token、零漏项）；⑤ 开源借鉴与自主创新占比（PyRUA 执行范式借鉴，治理/沙箱/平台融合自研，NOTICE 合规）。

## 八、诚实性声明

本作品所有"成功"均由环境权威裁判判定；未闭合必选义务时一律交付 WITHHELD 并列出清单。消融为受控策略实验（无 live LLM），已在文中与产物中明确标注。Demo 不依赖伪造数据；云端真实调用与控制台配置以实际部署为准。
