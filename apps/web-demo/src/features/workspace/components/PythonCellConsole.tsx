import { useState } from "react";
import { Braces, CheckCircle2, Image, ImageOff, Timer, AlertTriangle, XCircle } from "lucide-react";

/**
 * PythonCellConsole — Notebook 风格的代码化具身执行控制台。
 *
 * 每个 Cell 展示源码、执行耗时、env_steps、stdout/stderr 与原语调用数；
 * 醒目的 AST 沙箱审计绿标（0 sandbox_flags）与视觉节流徽章（未拉图 /
 * 触发 robo.show），让 token 节省与安全门禁一眼可见（R-2/R-3）。
 */

export interface PythonCellView {
  readonly index: number;
  readonly code: string;
  readonly stdout?: string;
  readonly stderr?: string;
  readonly exception?: string | null;
  readonly refused?: string | null;
  readonly sandboxFlags?: readonly string[];
  readonly primitiveCalls?: number;
  readonly envSteps?: number;
  readonly elapsedMs?: number;
  readonly imagesRequested?: readonly string[];
  readonly outcome?: string | null;
}

interface PythonCellConsoleProps {
  cells?: readonly PythonCellView[];
  compact?: boolean;
}

function CellBadges({ cell }: { cell: PythonCellView }) {
  const flags = cell.sandboxFlags ?? [];
  const images = cell.imagesRequested ?? [];
  const unknown = cell.outcome === "OUTCOME_UNKNOWN";
  return (
    <span style={{ display: "inline-flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
      {cell.refused ? (
        <span title={cell.refused} style={{ color: "#f87171", display: "inline-flex", gap: 4, alignItems: "center", fontSize: 11 }}>
          <XCircle size={12} /> 门禁拒绝 · {cell.refused}
        </span>
      ) : flags.length === 0 ? (
        <span style={{ color: "#34d399", display: "inline-flex", gap: 4, alignItems: "center", fontSize: 11 }}>
          <CheckCircle2 size={12} /> AST 审计 · 0 sandbox_flags
        </span>
      ) : (
        <span title={flags.join("\n")} style={{ color: "#fbbf24", display: "inline-flex", gap: 4, alignItems: "center", fontSize: 11 }}>
          <AlertTriangle size={12} /> {flags.length} sandbox_flags
        </span>
      )}
      {images.length === 0 ? (
        <span style={{ color: "#94a3b8", display: "inline-flex", gap: 4, alignItems: "center", fontSize: 11 }}>
          <ImageOff size={12} /> 本轮未拉图（节流）
        </span>
      ) : (
        <span style={{ color: "#38bdf8", display: "inline-flex", gap: 4, alignItems: "center", fontSize: 11 }}>
          <Image size={12} /> on-demand: {images.join(", ")}
        </span>
      )}
      {unknown && (
        <span style={{ color: "#f87171", fontSize: 11, fontWeight: 600 }}>
          OUTCOME_UNKNOWN · 已锁死禁重放
        </span>
      )}
    </span>
  );
}

export default function PythonCellConsole({ cells = [], compact = false }: PythonCellConsoleProps) {
  const [expanded, setExpanded] = useState<number | null>(cells[0]?.index ?? null);
  return (
    <section
      aria-label="Python Cell 控制台"
      style={{
        border: "1px solid #e2e8f0",
        borderRadius: 12,
        background: "#0f172a",
        color: "#e2e8f0",
        padding: compact ? 10 : 16,
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <header style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Braces size={16} color="#a78bfa" />
        <strong style={{ fontSize: 14 }}>Python Cell 执行控制台</strong>
        <span style={{ fontSize: 12, color: "#94a3b8" }}>
          {cells.length} 个 Cell · 独立隔离沙箱 · 代码即动作
        </span>
      </header>

      {cells.length === 0 && (
        <p style={{ fontSize: 12, color: "#64748b" }}>等待首个具身 Cell 下发。</p>
      )}

      <ol style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 8 }}>
        {cells.map((cell) => {
          const open = expanded === cell.index;
          return (
            <li key={cell.index} style={{ border: "1px solid #1e293b", borderRadius: 8, background: "#020617" }}>
              <button
                onClick={() => setExpanded(open ? null : cell.index)}
                style={{
                  width: "100%",
                  textAlign: "left",
                  background: "transparent",
                  border: "none",
                  color: "inherit",
                  padding: "8px 10px",
                  cursor: "pointer",
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                }}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 12, color: "#a78bfa" }}>Cell #{cell.index}</strong>
                  <span style={{ fontSize: 11, color: "#64748b", display: "inline-flex", alignItems: "center", gap: 4 }}>
                    <Timer size={11} /> {cell.elapsedMs !== undefined ? `${Math.round(cell.elapsedMs)} ms` : "—"}
                    {cell.envSteps !== undefined && ` · env_steps ${cell.envSteps}`}
                    {cell.primitiveCalls !== undefined && ` · 原语 ${cell.primitiveCalls}`}
                  </span>
                </span>
                <CellBadges cell={cell} />
              </button>
              {open && (
                <div style={{ padding: "0 10px 10px", display: "flex", flexDirection: "column", gap: 8 }}>
                  <pre
                    style={{
                      margin: 0,
                      background: "#0b1220",
                      borderRadius: 6,
                      padding: 10,
                      fontSize: 12,
                      lineHeight: 1.5,
                      overflowX: "auto",
                      color: "#bfdbfe",
                    }}
                  >
                    <code>{cell.code}</code>
                  </pre>
                  {cell.stdout && (
                    <pre style={{ margin: 0, fontSize: 11, color: "#86efac", whiteSpace: "pre-wrap" }}>stdout: {cell.stdout}</pre>
                  )}
                  {(cell.stderr || cell.exception) && (
                    <pre style={{ margin: 0, fontSize: 11, color: "#fca5a5", whiteSpace: "pre-wrap" }}>
                      {cell.stderr}{cell.exception ? `\n${cell.exception}` : ""}
                    </pre>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
