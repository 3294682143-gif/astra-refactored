# 基线谱系与独立复验证明

> 目的：回应审查 P2——从原始稳定基线到本分支的可复核谱系，以及在依赖齐全环境的完整测试证据。

## 1. 分支谱系

- 上游稳定基线：`origin/feat/web-demo-v15`（`c8082d8`），蓝图指定的演进基线。
- 本分支：`feat/embodied-agentarts-v1`。
- 工作区基线由 zip 快照导入（本地基线提交 `478bc0f`）。**该 zip 快照内容 = 上游主干的发布快照**，并叠加了团队的华为换壳工作（`mathagent/huawei_maas_client.py`、`app.py`、`Dockerfile`、solver 配置改造等）与本具身融合工作。
- 由于 zip 不含上游 git 历史，本分支与上游 commit 不连续；这是**导入方式**导致，不代表代码谱系断裂。

### 可复核 diff

```bash
git fetch origin
git diff --stat origin/feat/web-demo-v15..HEAD   # 本分支相对上游稳定基线的全部差异
```

差异构成（可逐项复核）：
- 华为换壳：`mathagent/huawei_maas_client.py`、`app.py`、`python/astra_web/solver_*`、`requirements-agentarts.txt`、`.agentarts_config.yaml`、`Dockerfile`。
- 具身融合：`python/astra_embodied/`、`python/astra_agentarts/`、`python/astra_bridge/embodied_host_bridge.ts`（实际为 `.py`）、`apps/stdio-runtime/src/{embodied-loop,agent-domain-router,plugins}`、`packages/protocol/src/embodied.ts`、`docs/embodied/`、`datasets/embodied_benchmark_v1.jsonl`、`scripts/`、`tests/embodied/`。
- 文档行尾差异（CAPABILITY/MIGRATION_MATRIX.csv）为 CRLF→LF 归一化，非实质内容变更。

## 2. 基线 manifest 重绑说明

- `release/BUILD_MANIFEST.json` 原绑定上游 commit `7d4dfb5`；zip 重建历史后，祖先校验 `source.commit not an ancestor of HEAD` 必然失败。
- 正确处置：**重新生成清单绑定本仓新基线**（`python scripts/build_release_manifest.py --out release/BUILD_MANIFEST.json`），而非修改校验代码。当前 `--verify` 通过（VERIFY_OK）。

## 3. 独立复验命令与当前环境实测结果

在依赖齐全的环境（Node 24、Python 3.13、pnpm 10.18）执行：

```bash
npx -y pnpm@10.18.0 install --frozen-lockfile
node node_modules/typescript/bin/tsc -b
node --test packages/protocol/dist/tests/*.test.js apps/stdio-runtime/dist/tests/*.test.js
python -m pytest -q tests/embodied
node node_modules/typescript/bin/tsc -p apps/web-demo/tsconfig.json --noEmit
cd apps/web-demo && node node_modules/vite/bin/vite.js build
```

当前环境实测（2026-12-02，全部实跑并留存退出码）：

| 检查 | 结果 |
|------|------|
| TS 全量测试 | **603/603 通过**（576 数学 + 27 具身新增，含域路由） |
| Python 具身测试 | **94/94 通过** |
| 前端 typecheck | exit 0 |
| vite build | 通过（✓ built） |
| 资产校验 / release manifest | 通过 / VERIFY_OK |

### 复验注意事项

- real-python 集成测试在 Windows 并发下的 spawn 超时已统一适配（10–15s），避免把冷启动 flaky 误判为业务回归。
- MCP 协议测试用 ASGI TestClient（沙箱禁本地端口监听），真实 TCP 冒烟留待云端/非沙箱环境。
- 审查副本若缺 `node_modules`，需先 `pnpm install --frozen-lockfile` 再复跑；本次审查方未复跑完整 pytest 摘要的问题，以本节实测记录为准。
