# Zygos / Astra → AgentArts 运行说明（按最终提交版流程）

> 对应原「使用说明」v15：`engine="ts"` · Host + TS AgentLoop（M1–M5）  
> 外壳：华为云 MaaS + AgentArts 运行时 **`zygos-math`**  
> 红线：`candidate_verified=false` · `strictAcceptance=NOT_PERFORMED`

## 已落地的默认配置

| 项 | 值 |
|---|---|
| 引擎 | `ASTRA_SOLVER_ENGINE=ts` |
| 预算 | 全量 profile：`MAX_MODEL_CALLS=200` … `PROBLEM_SECONDS=1200` |
| 模型 | `MODEL_*` → MaaS OpenAI 兼容 |
| 镜像 | `.../zygos-math:latest`（含 Node + release bundle） |
| 规格 | 2vCPU / 8192Mi（已写入 config） |

## 自测（SSH 到 ECS 后）

```bash
cd /root/math-agent && source .venv/bin/activate
set -a; source .env; set +a
export HUAWEICLOUD_SDK_AK HUAWEICLOUD_SDK_SK HUAWEICLOUD_SDK_REGION=cn-southwest-2

agentarts runtime start-session --agent zygos-math

# 1) 云端快速验通（lite，秒级返回）
agentarts invoke '{"message":"计算 17×19，只输出整数。","engine":"lite"}' --agent zygos-math

# 2) 正式 TS 流程：建议在 ECS 本地容器验（AgentArts 网关对长耗时易 524）
docker rm -f zygos-ts-check 2>/dev/null
docker run -d --name zygos-ts-check -p 18081:8080 \
  -e MODEL_API_KEY -e MODEL_NAME -e MODEL_URL \
  -e ASTRA_SOLVER_ENGINE=ts zygos-math:latest
curl -sS -m 300 -X POST http://127.0.0.1:18081/invocations \
  -H 'Content-Type: application/json' \
  -d '{"message":"Compute 17*19. Only give the integer.","engine":"ts","problem_seconds":180,"max_model_calls":24,"max_r0":1}'
```

## 说明

- 云端 **lite** 已验证返回 `323`。
- 云端 **ts** 可能因沙箱代理首包超时返回 HTTP 524（长求解阻塞到结束才写响应）；同镜像在 ECS 本机 Docker 上 ts 可跑通。
- 未设置 `ASTRA_STDIO_RUNTIME=dev` 时使用 `release/stdio-runtime.bundle.mjs`。
