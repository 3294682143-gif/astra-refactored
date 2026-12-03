import { useMemo, useState } from "react";
import { Camera, ShieldAlert, ShieldCheck, Activity } from "lucide-react";

/**
 * RobotViewportPanel — 具身三视角视口 + 零依赖 SVG 机械臂末端轨迹 + 碰撞告警。
 *
 * 相机帧只携带内容寻址引用（sha256），图像经 BFF 帧接口按需拉取；
 * 轨迹为 TCP 世界坐标点列，XY 俯视 + Z 剖面双图，碰撞/越限触发红色包络告警。
 */

export interface CameraFrame {
  readonly camera: string;
  readonly imageUrl?: string;
  readonly sha256?: string;
  readonly step?: number;
}

export interface TrajectoryPoint {
  readonly x: number;
  readonly y: number;
  readonly z: number;
}

interface RobotViewportPanelProps {
  frames?: readonly CameraFrame[];
  trajectory?: readonly TrajectoryPoint[];
  collisionViolations?: readonly string[];
  armsHomed?: boolean | null;
  /** Honest physics tier badge: tier1_cpu / tier2_mujoco (never fabricated). */
  backendTier?: string | null;
  compact?: boolean;
}

const CAMERA_LABEL: Record<string, string> = {
  cam_head: "主视角 cam_head",
  cam_left_wrist: "左腕微距",
  cam_right_wrist: "右腕微距",
};

const PITCH_NOTE = "工作区可达域：pitch≤45 全域可达（实测 19 关键点），高俯仰受腕部限位约束";

const TIER_LABEL: Record<string, string> = {
  tier1_cpu: "Backend Tier-1 · CPU Kinematics",
  tier2_mujoco: "Backend Tier-2 · MuJoCo Rigid Physics",
};

export default function RobotViewportPanel({
  frames = [],
  trajectory = [],
  collisionViolations = [],
  armsHomed = null,
  backendTier = null,
  compact = false,
}: RobotViewportPanelProps) {
  const cameras = frames.length > 0 ? frames.map((f) => f.camera) : ["cam_head", "cam_left_wrist", "cam_right_wrist"];
  const [activeCamera, setActiveCamera] = useState<string>(cameras[0] ?? "cam_head");
  const active = frames.find((f) => f.camera === activeCamera) ?? frames[0];
  const hasCollision = collisionViolations.length > 0;

  const { svgPath, zProfile } = useMemo(() => {
    if (trajectory.length === 0) return { svgPath: "", zProfile: "" };
    const xs = trajectory.map((p) => p.x);
    const ys = trajectory.map((p) => p.y);
    const minX = Math.min(...xs, -0.2), maxX = Math.max(...xs, 0.2);
    const minY = Math.min(...ys, -0.2), maxY = Math.max(...ys, 0.2);
    const toXY = (p: TrajectoryPoint) =>
      `${(40 + ((p.x - minX) / (maxX - minX || 1)) * 320).toFixed(1)},${(200 - ((p.y - minY) / (maxY - minY || 1)) * 160).toFixed(1)}`;
    const svgPath = trajectory.map((p, i) => `${i === 0 ? "M" : "L"}${toXY(p)}`).join(" ");
    const zs = trajectory.map((p) => p.z);
    const minZ = Math.min(...zs, 0.76), maxZ = Math.max(...zs, 1.0);
    const zProfile = trajectory
      .map((p, i) => {
        const px = 40 + (i / Math.max(1, trajectory.length - 1)) * 320;
        const py = 60 - ((p.z - minZ) / (maxZ - minZ || 1)) * 50;
        return `${i === 0 ? "M" : "L"}${px.toFixed(1)},${py.toFixed(1)}`;
      })
      .join(" ");
    return { svgPath, zProfile };
  }, [trajectory]);

  return (
    <section
      aria-label="具身视口"
      style={{
        border: `1px solid ${hasCollision ? "#ef4444" : "#e2e8f0"}`,
        borderRadius: 12,
        background: "#0f172a",
        color: "#e2e8f0",
        padding: compact ? 10 : 16,
        display: "flex",
        flexDirection: "column",
        gap: 12,
      }}
    >
      <header style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <Camera size={16} color="#38bdf8" />
        <strong style={{ fontSize: 14 }}>具身观测视口</strong>
        <span style={{ fontSize: 12, color: "#94a3b8" }}>图像按需回传 · 内容寻址</span>
        <span
          aria-label="后端物理层级"
          style={{
            fontSize: 11,
            padding: "2px 8px",
            borderRadius: 999,
            border: "1px solid #334155",
            color: backendTier === "tier2_mujoco" ? "#7dd3fc" : "#cbd5e1",
            background: backendTier === "tier2_mujoco" ? "#082f49" : "#1e293b",
          }}
        >
          {TIER_LABEL[backendTier ?? ""] ?? "Backend Tier 待上报"}
        </span>
        <span
          style={{
            marginLeft: "auto",
            fontSize: 12,
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
            color: armsHomed ? "#34d399" : "#fbbf24",
          }}
        >
          {armsHomed ? <ShieldCheck size={14} /> : <Activity size={14} />}
          {armsHomed === null ? "复位待核验" : armsHomed ? 'home("both") 已闭合' : "双臂未复位"}
        </span>
      </header>

      <nav style={{ display: "flex", gap: 6 }} aria-label="相机切换">
        {cameras.map((camera) => (
          <button
            key={camera}
            onClick={() => setActiveCamera(camera)}
            style={{
              fontSize: 12,
              padding: "4px 10px",
              borderRadius: 999,
              border: "1px solid #334155",
              background: activeCamera === camera ? "#1d4ed8" : "transparent",
              color: activeCamera === camera ? "#fff" : "#cbd5e1",
              cursor: "pointer",
            }}
          >
            {CAMERA_LABEL[camera] ?? camera}
          </button>
        ))}
      </nav>

      <div
        style={{
          borderRadius: 8,
          background: "#020617",
          minHeight: compact ? 120 : 180,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          overflow: "hidden",
        }}
      >
        {active?.imageUrl ? (
          <img src={active.imageUrl} alt={active.camera} style={{ maxWidth: "100%", maxHeight: 240 }} />
        ) : (
          <span style={{ fontSize: 12, color: "#64748b" }}>
            {active?.camera ?? "cam_head"} · 未请求图像（on-demand 节流中）
          </span>
        )}
      </div>

      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        <svg width={380} height={210} role="img" aria-label="TCP XY 俯视轨迹" style={{ background: "#020617", borderRadius: 8 }}>
          <text x={40} y={18} fill="#64748b" fontSize={11}>TCP 轨迹 · XY 俯视</text>
          <path d={svgPath} fill="none" stroke="#38bdf8" strokeWidth={2} />
        </svg>
        <svg width={380} height={90} role="img" aria-label="TCP Z 高度剖面" style={{ background: "#020617", borderRadius: 8 }}>
          <text x={40} y={16} fill="#64748b" fontSize={11}>Z 高度剖面（桌面 0.765m）</text>
          <path d={zProfile} fill="none" stroke="#a78bfa" strokeWidth={2} />
        </svg>
      </div>

      <footer style={{ fontSize: 12 }}>
        {hasCollision ? (
          <div role="alert" style={{ display: "flex", alignItems: "center", gap: 6, color: "#f87171", background: "#450a0a", borderRadius: 8, padding: "8px 10px" }}>
            <ShieldAlert size={16} />
            <span>碰撞包络告警：{collisionViolations.join("、")} —— 已拦截，参考预检 alternatives 调整位姿。</span>
          </div>
        ) : (
          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#34d399", background: "#022c22", borderRadius: 8, padding: "8px 10px" }}>
            <ShieldCheck size={16} />
            <span>无副作用预检通过，未见碰撞违例。{PITCH_NOTE}</span>
          </div>
        )}
      </footer>
    </section>
  );
}
