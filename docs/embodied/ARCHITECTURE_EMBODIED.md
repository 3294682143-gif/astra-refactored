# 天轭·智果具身（Zygos-Embodied on AgentArts）融合架构白皮书

> 作品：面向精密操作的可信代码化具身多智能体协同平台
> 赛题：华为 ICT 创新赛 · 赛题二《基于华为云 AgentArts 智能体开发平台的 Agent 设计和应用》
> 演进分支：`feat/embodied-agentarts-v1`（https://github.com/3294682143-gif/astra-refactored）
> 版本：v1.0 · 2026-12-01

## 1. 场景与真实痛点

面向**工业精密装配与智能实验室自动化**（双臂精密对齐、长程分拣复位、跨模态数理具身联动）。现有具身智能体落地的三大痛点：

1. **降本提速**：传统 Tool-Calling「一步一调大模型 + 全量多视角图像轰炸」，token 与延迟失控。
2. **物理安全与零漏项**：VLA/VLM 幻觉误报成功、原地重复碰桌、漏掉复位等收尾义务。
3. **云原生平台化**：缺少企业级的编排、知识、网关、托管与评估闭环。

## 2. 四层总体架构

```text
┌────────────────────────────────────────────────────────────────────┐
│  华为云 AgentArts（智果）                                            │
│  Studio 5-Agent 编排 · MaaS 多模态 · MCP Gateway(streamableHttp)     │
│  OBS+RAG 混合检索/Re-rank · Runtime 托管 · 三层 40+ 评估             │
├────────────────────────────────────────────────────────────────────┤
│  治理控制面（TS，运动员）                                             │
│  DomainPlugin 解耦：math 原路径零改动 / embodied 独立主循环            │
│  M1 义务 DAG → R0 三方安全会审 → 预算内执行 → 单调修复 → M5 严格交付   │
│  SessionLog __chain SHA-256 防篡改链 + 确定性重放                      │
├────────────────────────────────────────────────────────────────────┤
│  受信 Host（Python，裁判员）                                          │
│  独占模型调用/预算/8 字段身份重绑/物理执行门禁（R-1）                  │
│  RobotCellExecutionGate(AST 前审) + StatefulRobotCellSandbox          │
│  （独立子进程 + RoboRpcProxy，Worker 不持有仿真器/凭据，R-2）          │
├────────────────────────────────────────────────────────────────────┤
│  具身执行层（PyRUA-Lean 范式，Apache-2.0 借鉴）                       │
│  robo 原语（move_to/set_gripper/home/locate/back_project/show）      │
│  Tier 1 纯 NumPy 双臂仿真（真实 ARX-X5 FK/IK/碰撞，权威裁判）         │
│  RSI 技能蒸馏（3 种子回归入库）与零 LLM 复用                           │
└────────────────────────────────────────────────────────────────────┘
```

## 3. 六条不可妥协的工程红线（全部有测试落地）

| 红线 | 机制 | 验证 |
|------|------|------|
| R-1 跨进程物理隔离 | TS 无网络/密钥/仿真直连；Python Host 独占 | embodied_host_bridge 闭集 RPC |
| R-2 禁止宿主裸执行模型代码 | AST 前审 + 独立子进程沙箱 + RoboRpcProxy | 16 项逃逸/越权/死循环 100% 拦截 |
| R-3 有状态禁缓存、断连禁重放 | toolCacheable=false + OUTCOME_UNKNOWN 锁死 | 两次派发均 ADMITTED；断连后第二 cell 未执行 |
| R-4 四级物理证据不越级 | EXACT_KINEMATIC/SENSOR_VERIFIED/VISUAL_ESTIMATE/VLA_HEURISTIC | VLM 自证书永远不接受 |
| R-5 单调修复与诚实交付 | 物理见证 + ≥1 物理变量改变 + 未闭合强制 WITHHELD | 同参修复拒下发；漏 home 拒交付 |
| R-6 双保险可演示 | 云端实时 Demo + 本地免 Key 档案回放 | 帧接口 + 回放档案 + 消融产物 |

## 4. 5-Agent 协同分工（AgentArts Studio 编排映射）

1. **任务契约规划官（M1）**：任务 → 6 类 goalKind + 7 类义务 DAG + 6 维物理特征。
2. **R0 安全会审团（并行三分支）**：SCENE_GROUNDING / KINEMATIC_SAFETY / SKILL_MCP_COVERAGE；任一 ISSUES 触发至多 1 次契约修订，未通过零执行。
3. **代码化具身执行官（PyRUA-Lean）**：precheck（可缓存）+ 持久化 Python Cell（禁缓存）+ on-demand 视觉。
4. **物理证据审计与单调修复官（M4/M5）**：verify_scene 逐义务核验，失败有界修复，未达标 WITHHELD。
5. **RSI 技能蒸馏官（后置）**：全闭合时蒸馏轨迹为冻结技能并回灌 RAG；后续命中零 LLM 复用。

## 5. 量化效果（受控策略消融，Tier 1 CPU 仿真，严格同种子配对）

| 配置 | 规划调用 | 图像回传 | 漏复位 | 说明 |
|------|---------|---------|--------|------|
| Baseline-ToolCalling | 25 | 25 | 0 | 一步一调 + 全量回图 |
| Zygos-Embodied-Full | 9 | 0 | 0 | cell 组合 + on-demand + 完整治理 |
| Zygos-RSI-Distilled | **0** | 0 | 0 | 冻结技能零 LLM 复用 |
| Ablation-NoDAG | 8 | 0 | **3/3** | 无义务 DAG 时全部漏复位 |

消融产物：`python/astra_web/ablation_data/embodied_summary.json` + `embodied_problems.jsonl`（pairing.valid=true，3 实例 × 6 配置）。
PyRUA-Lean 原文献（真实模型）：成功率 63.1%→71.7%、输入 token 省 65%；本仓消融用于隔离治理机制价值，口径为受控策略。

## 6. 测试与验收现状

- 具身 Python 测试 **74/74 通过**（运动学/仿真/沙箱/MCP/RSI/执行器/Host/RAG/评估/帧接口）。
- TS 全量回归 **601/601 通过**（576 数学零回归 + 25 具身新增，含 Gate-2 七场景 E2E）。
- 前端 `tsc --noEmit` exit 0、`vite build` 通过。
- 待云端执行：MaaS 真实连通（`scripts/check_maas_connectivity.py`）、MCP 真实 TCP 冒烟、AgentArts 控制台 Studio/RAG/Gateway/Runtime 部署与三层评估跑分（需非沙箱环境）。

## 7. 开源合规与自主创新边界

PyRUA-Lean（Apache-2.0）提供具身执行范式与原语层参考（见 `python/astra_embodied/NOTICE` 的逐文件改造清单）；Zygos 双核可信治理、双层受控沙箱、AgentArts 深度融合与多维驾驶舱为本团队工程实现。文档与品牌中保留原著作权声明。
