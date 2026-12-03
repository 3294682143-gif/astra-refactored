# 部署双保险（R-6）：云端实时 Demo + 本地离线回放

本作品在任何网络/凭据条件下都可演示，且**永不伪造结果**。

## 路径 A：云端实时 Demo（AgentArts Runtime + MaaS）

- 运行时：`math-agent`（区域 cn-southwest-2 西南-贵阳一）。
- 入口：根目录 `app.py`（`app:app`，唯一正式入口）。
  - 数学问题 → 原 `ReasoningAgent → Python Host → Node TS AgentLoop` 链路。
  - 具身请求（`domain=embodied` 或携带 `task_family`）→ 具身执行器（Python Host 桥接 + v1.5 协议语义），返回完整治理事件轨迹。
- 镜像：**ARM64**（根目录 `Dockerfile`，推 SWR `swr.cn-southwest-2.myhuaweicloud.com/...`）。
- 凭据：`MODEL_API_KEY / MODEL_NAME / MODEL_URL` 环境变量注入，**密钥不进仓库**。
- 预算：`.agentarts_config.yaml` 统一 cloud 档（48/12/1/1/2、R0=0、600s，`ASTRA_PROFILE=cloud`）。

## 路径 B：本地离线回放（本目录）

随仓预置三份**真实** L2/L3 具身运行档案（由融合执行器在 Tier 1 CPU 仿真上真实产生，含 SHA-256 事件链）：

| 档案 | 任务 | 状态 |
|------|------|------|
| `python/astra_web/replay_data/stack_s0.json` | 双臂叠塔并复位 | SOLVED |
| `python/astra_web/replay_data/align_s3.json` | 精密对齐（保护聚团）并复位 | SOLVED |
| `python/astra_web/replay_data/solve_eq_s0.json` | 数理具身联动（读式→精确求解→抓取答案块） | SOLVED |

### 一键回放（免 Key / 免网络 / 免 Node）

```bash
python run_demo.py            # 打印三份档案的回放摘要并逐事件校验哈希链
python run_demo.py --serve    # 同时启动本地驾驶舱（uvicorn :8000）
```

### Docker Compose（隔离环境回放）

```bash
docker compose -f deploy/docker-compose.yml up
```

### 诚实性边界

- 回放档案是**真实运行记录**，不是手工编写；`run_demo.py` 会逐事件重算 SHA-256 链，篡改立即暴露。
- 云端与本地是两条独立证据链；任一不可用不影响另一条的可核验性。

## Tier-2 MuJoCo 真物理后端（Stage 4 新增）

- **默认仍是 Tier-1**：`ASTRA_EMBODIED_BACKEND` 缺省 `cpu`，毫秒级运动学仿真供 CI/回放；显式 `mujoco` 但环境未装包时 **fail-closed**（`BackendUnavailableError`），绝不静默降级冒充真物理；`auto` 按可导入性选择并如实打标 `backend_tier`。
- **镜像**：`deploy/Dockerfile.mcp-server` 预装 `libosmesa6/libgl1/ffmpeg`；`--build-arg INSTALL_MUJOCO=1` 构建期安装 `mujoco`（无 GPU 也可 CPU 离屏渲染）。
- **一键 Tier-2 驾驶舱**：

  ```bash
  docker compose -f deploy/docker-compose.yml --profile mujoco up --build
  # 环境：ASTRA_EMBODIED_BACKEND=mujoco、MUJOCO_GL=osmesa（有独显可改 egl），端口 8001
  ```

- **高清演示视频**（本机或服务器，需 `pip install mujoco` 与 ffmpeg）：

  ```bash
  python scripts/render_embodied_video.py --backend mujoco                 # 原生 3D 30fps MP4（三视角 + 治理 HUD）
  python scripts/render_embodied_video.py --backend cpu                    # Tier-1 诚实标注的关键帧回放
  python scripts/render_embodied_video.py --backend mujoco --split-compare # 追加 Tier-1/Tier-2 对比 PNG
  ```

- **真 MaaS 活体实验**：`python scripts/run_embodied_maas_live.py --backend mujoco --verify-rsi-reuse --record-video`（Stage 6 实跑项，需 MODEL_* 凭据）。
- Web 驾驶舱状态条展示 `Backend Tier-1 · CPU Kinematics` / `Backend Tier-2 · MuJoCo Rigid Physics` 标识，与后端实测元数据一致，杜绝口径混报。
