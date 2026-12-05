import { test } from "node:test";
import assert from "node:assert/strict";
import { AgentSession } from "@astra/runtime-core";
import { CoreEffectGate } from "@astra/math-gateway";
import { CoreR0PanelSession } from "@astra/math-review";
import { CoreMonotonicRepairGate } from "@astra/math-audit";

test("AgentSession optional capacities preserve math defaults and support embodied bounds", () => {
  const base = {
    sessionId: "s", problemHash: "0".repeat(64), maxModelCalls: 2, maxEffects: 2,
    remainingMs: 10000, now: () => 0,
  };
  assert.equal(new AgentSession(base).snapshot().modelCalls, 0);
  const session = new AgentSession({ ...base, effectCapacity: 2, traceCapacity: 4 });
  session.reserveEffect("effect-1");
  session.settleEffect("effect-1", "COMPLETE");
  session.reserveEffect("effect-2");
  session.settleEffect("effect-2", "COMPLETE");
  assert.throws(() => session.reserveEffect("effect-3"), /BUDGET_EXHAUSTED/);
});

test("CoreEffectGate caches only cacheable actions and latches unknown", () => {
  const gate = new CoreEffectGate<any, any>({ toolCacheable: (a) => a.readonly === true });
  const action = { readonly: true };
  assert.equal(gate.admit("p", action).status, "ADMITTED");
  gate.settle("p", "COMPLETE", { ok: true }, action);
  assert.equal(gate.admit("p", action).status, "CACHED");
  const stateful = { readonly: false };
  gate.admit("x", stateful);
  gate.settle("x", "COMPLETE", { ran: 1 }, stateful);
  assert.equal(gate.admit("x", stateful).status, "ADMITTED");
  gate.admit("y", stateful);
  gate.settle("y", "OUTCOME_UNKNOWN", null, stateful);
  assert.equal(gate.locked(), true);
  assert.throws(() => gate.admit("z", stateful), /OUTCOME_UNKNOWN/);
});

test("CoreR0PanelSession keeps independent roles and bounded revisions", async () => {
  const panel = new CoreR0PanelSession({
    roles: ["A", "B", "C"], parse: (text) => text === "VERDICT: PASS" ? "PASS" : "ISSUES",
    maxRevisions: 1,
  });
  const first = await panel.reviewRound((role) => role === "A" ? "VERDICT: ISSUES\nbad" : "VERDICT: PASS");
  assert.equal(first.approved, false);
  assert.equal(first.exhausted, false);
  const second = await panel.reviewRound(() => "VERDICT: PASS");
  assert.equal(second.approved, true);
  assert.equal(panel.revision(), 1);
  assert.equal(panel.reviews().length, 6);
});

test("CoreMonotonicRepairGate forwards real child defects", () => {
  const gate = new CoreMonotonicRepairGate<any, any>((parents, children) => ({
    admitted: children.length === 0, reason: children.length ? "new collision" : "ok",
  }));
  assert.equal(gate.check([{ kind: "old" }], [], {}).admitted, true);
  assert.equal(gate.check([{ kind: "old" }], [{ kind: "TABLE_COLLISION_RISK" }], {}).admitted, false);
});
