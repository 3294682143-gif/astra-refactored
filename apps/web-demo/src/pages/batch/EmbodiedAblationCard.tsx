import { useEffect, useState } from "react";
import { FlaskConical, AlertTriangle } from "lucide-react";
import {
  fetchEmbodiedAblation,
  type EmbodiedAblationSummary,
  type EmbodiedAblationConfig,
} from "@/api/client.ts";

/**
 * 具身配对消融卡片：真实读取 BFF 的 embodied_summary.json（受控策略消融，
 * Tier 1 CPU 仿真，pairing.valid 校验），绝不以演示数据冒充真实结果。
 */
export function EmbodiedAblationCard() {
  const [data, setData] = useState<EmbodiedAblationSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void fetchEmbodiedAblation().then((res) => {
      if (res.ok) setData(res.data);
      else setError(res.error.message);
    });
  }, []);

  const configs: [string, EmbodiedAblationConfig][] = Object.entries(data?.configs ?? {});

  return (
    <section
      aria-label="具身配对消融"
      style={{ border: "1px solid #e2e8f0", borderRadius: 12, padding: 16, background: "#fff" }}
    >
      <header style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
        <FlaskConical size={16} color="#7c3aed" />
        <strong style={{ fontSize: 14 }}>具身配对消融（6 配置 · 严格同种子）</strong>
        {data?.pairing?.valid === true && (
          <span style={{ fontSize: 11, color: "#059669" }}>pairing.valid ✓</span>
        )}
      </header>
      {error && (
        <p role="alert" style={{ fontSize: 12, color: "#dc2626" }}>
          <AlertTriangle size={12} /> 具身消融产物读取失败：{error}（未生成时可运行 scripts/run_embodied_ablation.py）
        </p>
      )}
      {!error && configs.length === 0 && (
        <p style={{ fontSize: 12, color: "#64748b" }}>暂无具身消融产物。</p>
      )}
      {configs.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ textAlign: "left", color: "#475569" }}>
                <th>配置</th><th>成功率</th><th>规划调用</th><th>图像回传</th><th>漏复位</th><th>RSI 复用</th>
              </tr>
            </thead>
            <tbody>
              {configs.map(([name, cfg]) => (
                <tr key={name} style={{ borderTop: "1px solid #f1f5f9" }}>
                  <td style={{ padding: "6px 4px" }}>{name}</td>
                  <td>{Math.round(cfg.success_rate * 100)}%</td>
                  <td>{cfg.mean_planner_calls.toFixed(1)}</td>
                  <td>{cfg.mean_images_returned.toFixed(1)}</td>
                  <td style={{ color: cfg.missed_homing_runs > 0 ? "#dc2626" : "#059669" }}>
                    {cfg.missed_homing_runs}
                  </td>
                  <td>{cfg.rsi_reuse_runs}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p style={{ fontSize: 11, color: "#64748b", marginTop: 8 }}>
            {data?.method ?? "受控策略消融（Tier 1 CPU 仿真，非 live LLM 基准）"}
          </p>
        </div>
      )}
    </section>
  );
}
