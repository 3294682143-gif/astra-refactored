import { test } from "node:test";
import assert from "node:assert/strict";
import {
  EmbodiedDomainPlugin,
  buildEmbodiedR0RolePrompts,
  classifyEmbodiedGoal,
  compileEmbodiedContract,
  evaluateEmbodiedClosureDefects,
  routeEmbodiedKnowledge,
  validateEmbodiedMonotonicRepair,
} from "../src/plugins/embodied-plugin.js";

test("M1 goal classification covers the six goal kinds", () => {
  assert.equal(classifyEmbodiedGoal("stack the red blocks into a tower"), "PICK_PLACE");
  assert.equal(classifyEmbodiedGoal("insert the peg into the slot"), "ASSEMBLY");
  assert.equal(classifyEmbodiedGoal("align the blocks along the line"), "ALIGNMENT");
  assert.equal(classifyEmbodiedGoal("open the drawer and close the door"), "ARTICULATED_MANIP");
  assert.equal(classifyEmbodiedGoal("organize the table and tidy all tools"), "MULTI_STEP_CHORE");
  assert.equal(classifyEmbodiedGoal("solve the equation and place the answer digit"), "MATH_EMBODIED_HYBRID");
  assert.equal(classifyEmbodiedGoal("stack the blocks after solving 2*x + 1 = 5"), "MATH_EMBODIED_HYBRID");
});

test("M1 contract carries the full obligation DAG and physical features", () => {
  const contract = compileEmbodiedContract("用双臂分拣奇偶数字块并复位");
  assert.equal(contract.obligations.length, 7);
  assert.equal(contract.dag[0]![0], "TARGET_GROUNDED");
  assert.equal(contract.features.mathLogicHybrid, true);
  assert.equal(contract.features.dualArmCoord, true);
});

test("R0 panel has three isolated safety roles with physical red lines", () => {
  const prompts = buildEmbodiedR0RolePrompts();
  assert.deepEqual(Object.keys(prompts).sort(), ["KINEMATIC_SAFETY", "SCENE_GROUNDING", "SKILL_MCP_COVERAGE"]);
  assert.equal(prompts.SCENE_GROUNDING!.role, "SCENE_GROUNDING");
  assert.match(prompts.KINEMATIC_SAFETY!.prompt, /precheck/);
  assert.match(prompts.KINEMATIC_SAFETY!.prompt, /pitch<=45/);
  assert.match(prompts.SKILL_MCP_COVERAGE!.prompt, /home\("both"\)/);
  assert.match(prompts.SCENE_GROUNDING!.prompt, /robo\.locate/);
});

test("6-dim routing tags RAG features and adds math asset for hybrids", () => {
  const hybrid = compileEmbodiedContract("solve the equation and place the digit");
  const advice = routeEmbodiedKnowledge(hybrid);
  assert.ok(advice.toolNames.includes("zygos_math_asset"));
  assert.ok(advice.ragTags.includes("mathLogicHybrid"));
  const plain = routeEmbodiedKnowledge(compileEmbodiedContract("stack the blocks"));
  assert.ok(!plain.toolNames.includes("zygos_math_asset"));
  assert.ok(plain.toolNames.includes("embodied_kinematic_precheck"));
});

test("8-class physical closure defects fire on their witnesses", () => {
  const defects = evaluateEmbodiedClosureDefects(null, [
    { ok: false, reason: "ik_unreachable" },
    { collides: true, violations: ["joint3"] },
    { refused: "SANDBOX_DENIED_IMPORT" },
    { outcome: "OUTCOME_UNKNOWN" },
    { claimedGrasp: true, holding: null },
    { deviationM: 0.03 },
    { displaced: ["cluster 1"] },
    { claimedDone: true, armsHomed: false },
  ]);
  const kinds = defects.map((defect) => defect.kind);
  for (const expected of [
    "IK_UNREACHABLE", "TABLE_COLLISION_RISK", "SANDBOX_POLICY_VIOLATION", "BUDGET_OVERRUN",
    "GRASP_UNCONFIRMED", "PLACEMENT_OFFSET_EXCEEDED", "COLLATERAL_DISPLACEMENT", "ARMS_NOT_HOMED",
  ]) {
    assert.ok(kinds.includes(expected), expected);
  }
  assert.equal(defects.length, 8);
});

test("clean observations produce no closure defects", () => {
  const defects = evaluateEmbodiedClosureDefects(null, [
    { ok: true, holding: "red block", deviationM: 0.004, armsHomed: true },
  ]);
  assert.equal(defects.length, 0);
});

test("monotone repair requires a witness and a changed physical variable (R-5)", () => {
  const parent = [{ kind: "IK_UNREACHABLE", detail: "ik_unreachable" }];
  assert.equal(validateEmbodiedMonotonicRepair([], [], { witness: "w", changedVariables: ["pitch"] }).admitted, false);
  assert.equal(validateEmbodiedMonotonicRepair(parent, [], { changedVariables: ["pitch"] }).admitted, false);
  assert.equal(validateEmbodiedMonotonicRepair(parent, [], { witness: "w", changedVariables: [] }).admitted, false);
  assert.equal(validateEmbodiedMonotonicRepair(parent, [], { witness: "w", changedVariables: ["pitch"], repeatsFailedParameters: true }).admitted, false);
  const ok = validateEmbodiedMonotonicRepair(parent, [], { witness: "ik_error@wp3", changedVariables: ["pitch"] });
  assert.equal(ok.admitted, true);
});

test("monotone repair rejects newly introduced physical hazards", () => {
  const parent = [{ kind: "IK_UNREACHABLE", detail: "ik_unreachable" }];
  const child = [{ kind: "TABLE_COLLISION_RISK", detail: "collides" }];
  const verdict = validateEmbodiedMonotonicRepair(parent, child, { witness: "w", changedVariables: ["pitch"] });
  assert.equal(verdict.admitted, false);
  assert.match(verdict.reason, /hazards/);
});

test("VLM self-certificates are never accepted as physical proof (R-4)", () => {
  const cert = EmbodiedDomainPlugin.extractSelfCertificate({ claim: "success" });
  assert.equal(cert.accepted, false);
  assert.match(cert.reason, /VLA_HEURISTIC/);
});
