import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  AGENT_HOST_V15_EMBODIED_METHODS,
  AGENT_HOST_V15_EMBODIED_VERSION,
  EMBODIED_OBLIGATION_DAG,
  allowsFiniteFloatsForVersion,
  clampEmbodiedBudget,
  evidenceSatisfies,
} from "@astra/protocol";
import { SESSION_LOG_KIND } from "@astra/runtime-core";
import { P3EffectGate } from "@astra/math-gateway";

const base = Object.freeze({
  sessionId: "embodied-session",
  problemHash: "0".repeat(64),
  contractVersion: 1,
  taskId: "task-1",
  scopeId: "1".repeat(64),
});
const toolAction = Object.freeze({ action: "tool", name: "exact_check_expr", args: { expr: "1+1" }, scope: "demo" });

function admitted(result: any): any {
  assert.equal(result.status, "ADMITTED");
  return result.request;
}

function receiptFor(request: any, status = "COMPLETE") {
  const observation = JSON.stringify({ ok: true });
  return {
    effectId: request.effectId,
    binding: request.binding,
    status,
    source: "PROGRAM_OBSERVATION",
    observation,
    observationHash: createHash("sha256").update(observation, "utf8").digest("hex"),
    level: "PROVISIONAL",
    checkResult: "UNKNOWN",
  };
}

test("v1.5 frames allow finite floats, older versions do not", () => {
  assert.equal(allowsFiniteFloatsForVersion("1.5-embodied-agentarts"), true);
  assert.equal(allowsFiniteFloatsForVersion("1.4-unified-math-assets"), true);
  assert.equal(allowsFiniteFloatsForVersion("1.3-agent-loop-preview"), false);
  assert.equal(allowsFiniteFloatsForVersion(undefined), false);
});

test("v1.5 method whitelist extends the frozen v1.4 nine", () => {
  assert.equal(AGENT_HOST_V15_EMBODIED_METHODS.length, 16);
  assert.deepEqual([...AGENT_HOST_V15_EMBODIED_METHODS].slice(9), [
    "embodied.observe",
    "embodied.kinematic_precheck",
    "embodied.cell_execute",
    "embodied.verify_scene",
    "embodied.distill_skill",
    "embodied.try_rsi_reuse",
    "embodied.math_asset",
  ]);
  assert.equal(AGENT_HOST_V15_EMBODIED_VERSION, "1.5-embodied-agentarts");
});

test("session log accepts the five embodied event kinds", () => {
  for (const kind of ["PERCEPTION_FRAME", "PYTHON_CELL", "KINEMATIC_CHECK", "MOTION_RECEIPT", "RSI_DISTILL"]) {
    assert.ok((SESSION_LOG_KIND as readonly string[]).includes(kind), kind);
  }
});

test("evidence tiers never upgrade (R-4)", () => {
  assert.equal(evidenceSatisfies("VLA_HEURISTIC", "EXACT_KINEMATIC"), false);
  assert.equal(evidenceSatisfies("VISUAL_ESTIMATE", "SENSOR_VERIFIED"), false);
  assert.equal(evidenceSatisfies("EXACT_KINEMATIC", "VISUAL_ESTIMATE"), true);
  assert.equal(evidenceSatisfies("SENSOR_VERIFIED", "SENSOR_VERIFIED"), true);
});

test("obligation DAG runs grounding first and scene verdict last", () => {
  assert.equal(EMBODIED_OBLIGATION_DAG[0]![0], "TARGET_GROUNDED");
  assert.equal(EMBODIED_OBLIGATION_DAG.at(-1)![1], "SCENE_VERIFIED");
});

test("embodied budget clamps to contract bounds", () => {
  const budget = clampEmbodiedBudget({ maxCells: 0, maxPrechecks: 999, maxEnvSteps: 50 });
  assert.equal(budget.maxCells, 1);
  assert.equal(budget.maxPrechecks, 64);
  assert.equal(budget.maxEnvSteps, 100);
  assert.equal(clampEmbodiedBudget({}).maxCells, 24);
  assert.equal(clampEmbodiedBudget({ maxCells: 40 }).maxCells, 40);
});

test("non-cacheable physical effects are never served from cache (R-3)", () => {
  const gate = new P3EffectGate(base, 4, 1);
  gate.toolCacheable = () => false;
  const first = admitted(gate.admit(toolAction, { ...base, sourceRequestId: "model-1" }, 3, 100000));
  gate.markDispatched(first.effectId);
  gate.settle(receiptFor(first));
  const second = gate.admit(toolAction, { ...base, sourceRequestId: "model-2" }, 3, 100000);
  assert.equal(second.status, "ADMITTED");
});

test("cacheable effects keep the v1.4 cached path (zero regression)", () => {
  const gate = new P3EffectGate(base, 4, 1);
  const first = admitted(gate.admit(toolAction, { ...base, sourceRequestId: "model-1" }, 3, 100000));
  gate.markDispatched(first.effectId);
  gate.settle(receiptFor(first));
  const second = gate.admit(toolAction, { ...base, sourceRequestId: "model-2" }, 3, 100000);
  assert.equal(second.status, "CACHED");
});

test("unknown settlement locks the gate against replay (R-3)", () => {
  const gate = new P3EffectGate(base, 4, 1);
  gate.toolCacheable = () => false;
  const first = admitted(gate.admit(toolAction, { ...base, sourceRequestId: "model-1" }, 3, 100000));
  gate.markDispatched(first.effectId);
  gate.settle(receiptFor(first, "UNKNOWN"));
  assert.throws(() => gate.admit(toolAction, { ...base, sourceRequestId: "model-2" }, 3, 100000));
});
