import { useEffect, useState } from "react";
import { BookOpen, Boxes, CheckCircle2 } from "lucide-react";
import {
  fetchEmbodiedRagCorpus,
  fetchEmbodiedSkills,
  type EmbodiedRagCorpusInfo,
  type EmbodiedSkillCard,
} from "@/api/client.ts";

/**
 * RSI 技能与 RAG 语料资产中心：真实读取已认证技能卡片（含种子回归与
 * SHA-256 清单）和 RAG 语料切片统计；缺失时显示未知态，不编造资产。
 */
export function EmbodiedSkillsPanel() {
  const [skills, setSkills] = useState<EmbodiedSkillCard[]>([]);
  const [corpus, setCorpus] = useState<EmbodiedRagCorpusInfo | null>(null);

  useEffect(() => {
    void fetchEmbodiedSkills().then((res) => {
      if (res.ok) setSkills(res.data.skills);
    });
    void fetchEmbodiedRagCorpus().then((res) => {
      if (res.ok) setCorpus(res.data);
    });
  }, []);

  return (
    <section
      aria-label="RSI 技能与 RAG 语料"
      style={{ border: "1px solid #e2e8f0", borderRadius: 12, padding: 16, background: "#fff", display: "flex", flexDirection: "column", gap: 12 }}
    >
      <header style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Boxes size={16} color="#0ea5e9" />
        <strong style={{ fontSize: 14 }}>RSI 技能中心 · RAG 语料</strong>
      </header>

      <div>
        <h4 style={{ fontSize: 12, color: "#475569", margin: "0 0 6px" }}>已认证技能（零 LLM 复用）</h4>
        {skills.length === 0 && <p style={{ fontSize: 12, color: "#64748b" }}>暂无已认证技能。</p>}
        <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
          {skills.map((skill) => (
            <li key={skill.skill_name} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
              <CheckCircle2 size={13} color={skill.admitted ? "#059669" : "#dc2626"} />
              <strong>{skill.skill_name}</strong>
              <span style={{ color: "#64748b" }}>{skill.task_family}</span>
              <span style={{ color: "#475569" }}>
                回归 {skill.seed_regression?.pass ?? "?"}/{skill.seed_regression?.total ?? "?"}
              </span>
              <code style={{ color: "#94a3b8", fontSize: 11 }}>
                {(skill.skill_sha256 ?? "").slice(0, 12)}…
              </code>
            </li>
          ))}
        </ul>
      </div>

      <div>
        <h4 style={{ fontSize: 12, color: "#475569", margin: "0 0 6px" }}>
          <BookOpen size={12} style={{ verticalAlign: "-2px" }} /> RAG 语料（四段式切片 + 6 维特征标签）
        </h4>
        {corpus?.available ? (
          <p style={{ fontSize: 12, color: "#334155", margin: 0 }}>
            切片 {corpus.manifest?.slices ?? corpus.slice_count} 片 · 语料 SHA-256{" "}
            <code style={{ fontSize: 11 }}>{(corpus.manifest?.corpus_sha256 ?? "").slice(0, 16)}…</code>
          </p>
        ) : (
          <p style={{ fontSize: 12, color: "#64748b", margin: 0 }}>
            语料包未生成（可运行 rag_corpus_builder.export_corpus 生成后重载）。
          </p>
        )}
      </div>
    </section>
  );
}
