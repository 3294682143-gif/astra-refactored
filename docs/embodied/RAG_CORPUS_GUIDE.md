# AgentArts RAG 知识库构建与 Re-rank 调优指南

> 语料工程目标：把机器人物理手册与 RSI 技能转化为**防误用、可召回、可精排**的企业级知识资产。
> 实现：`python/astra_agentarts/rag_corpus_builder.py`；清单：`mcp_gateway_manifest.json` 的 `rag` 段。

## 1. 语料来源

- `python/astra_embodied/knowledge/` 四大手册：
  - `arx5_workspace_safety.md`（坐标系、可达边界表、碰撞余量、关节限位）
  - `gripper_force_and_grasp.md`（夹爪开合度-物宽公式、顶抓/侧抓、抓取确认）
  - `perception_and_occlusion.md`（多视角消歧、遮挡补测、on-demand 视觉）
  - `recovery_and_homing_rules.md`（单调修复、OUTCOME_UNKNOWN、复位与诚实交付）
- `python/astra_embodied/rsi_skills/*.json`：已认证技能的元数据卡片（触发条件、参数签名、实测通过率、SHA-256）。

## 2. Zygos 四段式防误用切片法

每个手册强制四段结构，切片器按段头拆分为细粒度片段：

| 段 | section 键 | 作用 |
|----|-----------|------|
| 适用条件 | `conditions` | 明确手册适用前提，防止越界套用 |
| 标准操作规程 | `procedure` | 可执行步骤与公式（含可达边界表、夹爪公式） |
| 典型误用负例 | `misuse` | 反例驱动安全（如 pitch=90 远点抓取、原地重复失败参数） |
| 验证边界 | `verificationBoundary` | 声明证据等级与仿真/真机边界，防止误当物理仿真 |

- 切片粒度：每手册 overview + 4 段 ≈ 5 片，四手册 ≈ 20 片；RSI 技能各 1 片。
- 每片携带：`id / title / section / text / source / tags / sha256`。
- 标签：6 维物理特征（dualArmCoord、precisionInsertion、articulatedOrPush、multiTargetLongHorizon、occlusionOrAmbiguity、mathLogicHybrid）自动标注，支撑按任务特征动态召回。

## 3. 构建与导出

```bash
# 生成 slices.jsonl + manifest.json（含语料 SHA-256 清单）
python -c "from python.astra_agentarts.rag_corpus_builder import export_corpus; \
  print(export_corpus('var/rag_corpus', 'python/astra_embodied/knowledge', 'python/astra_embodied/rsi_skills'))"
```

产物：`slices.jsonl`（逐片 JSONL）+ `manifest.json`（片数、手册清单、corpus_sha256）。
可选 OBS 上传：`upload_to_obs(out_dir, bucket='obs-zygos-embodied-kb')`——未安装 esdk-obs-python 或未配置 AK/SK 时**明确跳过**，可在 AgentArts 控制台手动导入 slices.jsonl。

## 4. AgentArts 知识库配置（控制台）

1. 创建 OBS 桶 `obs-zygos-embodied-kb`，上传 `slices.jsonl`。
2. AgentArts 知识库导入该桶语料，开启**关键词 + 向量混合检索**。
3. 开启 **Re-rank 精排**，召回 Top-3 片段注入规划官上下文。
4. 按 6 维物理特征标签做召回过滤：任务先经 M1 提取特征（如 `mathLogicHybrid`），仅召回相关手册片段，减少静态 prompt 冗余。

## 5. Re-rank 调优与验证方法

- **命中验证**：对 `stack_blocks`（叠塔）应命中复位/夹爪/可达域片段；对 `solve_equation`（数理联动）应命中 `mathLogicHybrid` 相关片段与数学算子说明。
- **误用拦截验证**：查询"如何抓取远处积木"应返回 pitch≤45 可达域与负例，而非任意姿态。
- **消融对比**：关闭 RAG 与开启 RAG 对比 R0 会审一次通过率与规划轮次（评估指标经 `eval_exporter.py` 导出）。
- **语料一致性**：`manifest.corpus_sha256` 变更即提示内容更新，便于版本化与审计。

## 6. 验证边界

- 手册数值来自 Tier 1 运动学级仿真实证，不含动力学/接触力；真机部署需重新标定。
- RAG 片段是治理与操作的约束知识，**不构成物理证据**；义务闭合只接受环境裁判与四级证据。
