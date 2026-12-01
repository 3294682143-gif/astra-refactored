# Zygos / Astra → AgentArts 运行说明（按最终提交版流程）

> 对应原「使用说明」v15：`engine="ts"` · Host + TS AgentLoop（M1–M5）  
> 外壳：华为云 MaaS + AgentArts 运行时 **`zygos-math`**  
> 红线：`candidate_verified=false` · `strictAcceptance=NOT_PERFORMED`

## 已落地的默认配置

| 项 | 值 |
|---|---|
| 引擎 | `ASTRA_SOLVER_ENGINE=ts` |
| 默认档 | `ASTRA_PROFILE=cloud`（Host+Node 正式路径；共识/R2 保留，R0 默认关，约 1–2 分钟） |
| 全量档 | `ASTRA_PROFILE=full` → 使用说明全量预算（`PROBLEM_SECONDS=1200` 等；建议 ECS 本地跑） |
| 预算地板 | `ASTRA_TS_MIN_PROBLEM_SECONDS`（过短会 Unsolved/`OUTCOME_UNKNOWN`） |
| 模型 | `MODEL_*` → MaaS OpenAI 兼容 |
| 镜像 | `.../zygos-math:latest`（含 Node + release bundle） |

## 自测（SSH 到 ECS 后）

```bash
cd /root/math-agent && source .venv/bin/activate
set -a; source .env; set +a
export HUAWEICLOUD_SDK_AK HUAWEICLOUD_SDK_SK HUAWEICLOUD_SDK_REGION=cn-southwest-2

agentarts runtime start-session --agent zygos-math

# 1) 云端正式 TS（默认 cloud 档，约 1–2 分钟）
agentarts invoke '{"message":"Compute 17*19. Only give the integer.","engine":"ts"}' --agent zygos-math --timeout 300

# 2) 需要时再开 lite
agentarts invoke '{"message":"计算 17×19，只输出整数。","engine":"lite"}' --agent zygos-math
```

## 说明

- 根因修复：过短 `problem_seconds` 会在截止前把 COMPLETE 判成 `OUTCOME_UNKNOWN`，随后 Host `FIELD_VALUE` → `Unsolved.`
- 云端 **ts** 已用 cloud 档验证返回 `323`（`REVIEWS_COMPLETE` / `BEST_EFFORT_CANDIDATE`）。
- 全量 R0+高共识仍可能超过网关时限；评测用 `ASTRA_PROFILE=full` 并在 ECS 本地 Docker 跑。
- 未设置 `ASTRA_STDIO_RUNTIME=dev` 时使用 `release/stdio-runtime.bundle.mjs`。
