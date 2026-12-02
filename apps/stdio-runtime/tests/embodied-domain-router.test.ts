import { test } from "node:test";
import assert from "node:assert/strict";
import { EMBODIED_OBLIGATION } from "@astra/protocol";
import type { AgentLoopResult } from "@astra/protocol";
import { runAgentLoopWithDomain } from "../src/agent-domain-router.js";
import type { EmbodiedRunResult } from "../src/embodied-loop.js";
import { reactivePorts } from "./agent-loop-test-support.js";

function embodiedPorts() {
  const queue = [
    JSON.stringify({ action: "cell", code: "robo.home('both')" }),
    JSON.stringify({ action: "finish" }),
  ];
  return {
    generate: ({ role }: any) => ({
      text: role === "executor" ? (queue.length > 1 ? queue.shift()! : queue[0]!) : "VERDICT: PASS",
    }),
    observe: () => ({}),
    precheck: () => ({ reachable: true, collides: false, ok: true }),
    executeCell: () => ({
      stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
      primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
    }),
    verifyScene: () => ({
      results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
      open_obligations: [], judge: { solved: true },
    }),
    distillSkill: () => ({ admitted: true, skill_sha256: "ab".repeat(32) }),
  };
}

test("domain router dispatches embodied runs to the DomainPlugin-governed loop", async () => {
  const result = await runAgentLoopWithDomain(
    "stack the blocks", "dom-1",
    { domain: "embodied", remainingMs: 60000 },
    embodiedPorts(),
  ) as EmbodiedRunResult;
  assert.equal(result.status, "SOLVED");
  assert.equal(result.strictAcceptance, "PERFORMED");
  assert.ok("openObligations" in result);
  assert.ok("sessionLog" in result);
});

test("domain router delegates math/default runs to the untouched math loop", async () => {
  // Mirrors the known-good agent-loop.test.ts call shape (minimal options).
  const options = { domain: "math" as const, remainingMs: 5000, now: () => 0 };
  const full = reactivePorts();
  // Mirror agent-loop.test.ts: ports are narrowed to { model, effect } only.
  const result = await runAgentLoopWithDomain(
    "Compute 2+3", "dom-2", options,
    { model: full.model, effect: full.effect },
  ) as AgentLoopResult;
  assert.ok(result.summary.modelCalls > 0);
  assert.ok("privateState" in result);
});
