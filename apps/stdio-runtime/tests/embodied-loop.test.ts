import { test } from "node:test";
import assert from "node:assert/strict";
import { EMBODIED_OBLIGATION } from "@astra/protocol";
import { runEmbodiedAgentLoop, type EmbodiedPorts } from "../src/embodied-loop.js";
import { buildEmbodiedR0RolePrompts } from "../src/plugins/embodied-plugin.js";

const CELL_OK = {
  stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
  primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
};
const VERIFY_OK = {
  results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
  open_obligations: [], judge: { solved: true },
};
const SUCCESS_SCRIPT = [
  JSON.stringify({ action: "precheck", arm: "left", target_xyz: [0, 0, 0.8], pitch: 45 }),
  JSON.stringify({ action: "cell", code: "robo.home('both')" }),
  JSON.stringify({ action: "finish" }),
];

interface Script {
  r0?: (role: string, revision: number) => string;
  executor?: string[];
  precheck?: (input: any) => unknown;
  cell?: (input: any) => unknown;
  verify?: () => unknown;
  distill?: () => unknown;
}

function portsFor(script: Script) {
  const queue = [...(script.executor ?? SUCCESS_SCRIPT)];
  const calls = { cells: 0, prechecks: 0, repairsRejected: 0 };
  const ports: EmbodiedPorts = {
    generate: ({ role, context }) => {
      if (role === "executor") {
        const next = queue.length > 1 ? queue.shift()! : queue[0]!;
        return { text: next };
      }
      const revision = (context as any)?.revision ?? 0;
      return { text: script.r0 ? script.r0(role, revision) : "VERDICT: PASS" };
    },
    observe: () => ({}),
    precheck: (input) => {
      calls.prechecks += 1;
      return script.precheck ? script.precheck(input) as any : { reachable: true, collides: false, ok: true };
    },
    executeCell: (input) => {
      calls.cells += 1;
      return script.cell ? script.cell(input) as any : { ...CELL_OK };
    },
    verifyScene: () => (script.verify ? script.verify() : VERIFY_OK) as any,
    distillSkill: () => (script.distill ? script.distill() : { admitted: true, skill_sha256: "ab".repeat(32) }) as any,
  };
  return { ports, calls };
}

function kindsOf(result: any): string[] {
  return result.sessionLog.events().map((event: any) => event.kind);
}

test("Phase2: every R0 role receives a bounded verdict-only output contract", () => {
  for (const { prompt } of Object.values(buildEmbodiedR0RolePrompts())) {
    assert.match(prompt, /For PASS, output only the verdict line/u);
    assert.match(prompt, /at most three short bullets/u);
    assert.match(prompt, /within 600 characters/u);
    assert.match(prompt, /FIRST line must be exactly/u);
  }
});

test("Phase2: planner and executor use the registered gripper primitive", async () => {
  const requests: { role: string; prompt: string }[] = [];
  const { ports } = portsFor({});
  ports.observe = () => ({
    task_instruction: "7 + ? = 12: place the answer digit in the slot",
    scene_summary: [],
  });
  const originalGenerate = ports.generate;
  ports.generate = (request) => {
    requests.push(request);
    return originalGenerate(request);
  };
  await runEmbodiedAgentLoop(
    "Solve 2*x + 1 = 5, then place the digit", "s-gripper-api",
    { taskFamily: "solve_equation", seed: 0 }, ports,
  );
  const planner = requests.find((request) => request.role === "planner");
  const executor = requests.find((request) => request.role === "executor");
  assert.match(planner!.prompt, /robo\.set_gripper\(arm, "close"\) returns holding != None/u);
  assert.match(planner!.prompt, /at most 7 short numbered lines/u);
  assert.match(planner!.prompt, /900 characters/u);
  assert.match(planner!.prompt, /only registered motion primitive: robo\.move_to/u);
  assert.match(planner!.prompt, /no move_to_pose or pick_place/u);
  assert.match(planner!.prompt, /same side as the observed target/u);
  assert.match(planner!.prompt, /after a confirmed grasp, lift vertically 10 cm before any lateral motion/u);
  assert.match(planner!.prompt, /Every physical cell ends at a high safe/u);
  assert.match(executor!.prompt, /after a confirmed grasp, lift vertically 10 cm before any lateral motion/iu);
  assert.match(planner!.prompt, /ALWAYS call zygos_math_asset first/u);
  assert.match(planner!.prompt, /Authoritative scene instruction: 7 \+ \? = 12/u);
  assert.match(executor!.prompt, /Authoritative scene instruction: 7 \+ \? = 12/u);
  assert.match(executor!.prompt, /list\(loc\.center_xyz\)/u);
  assert.match(executor!.prompt, /Recent cell code:/u);
  assert.match(executor!.prompt, /require g\.holding is not None/u);
  assert.match(executor!.prompt, /Do not repeat approach or math_asset/u);
  assert.match(executor!.prompt, /check result\.ok and result\.final_dist_m/u);
  assert.match(executor!.prompt, /robo\.set_gripper\(arm, "open"\|"close"\)/u);
  assert.match(executor!.prompt, /Always pass "left"\|"right" as set_gripper's first argument/u);
  assert.match(executor!.prompt, /no open_gripper or close_gripper primitives/u);
  assert.match(executor!.prompt, /gripper_state\[arm\]\.holding/u);
  assert.match(executor!.prompt, /the grasp is COMPLETE/u);
  assert.match(executor!.prompt, /operations\[\]/u);
  assert.match(executor!.prompt, /when move_to returned ok=true for a target/u);
  assert.match(executor!.prompt, /Treat plan as an ORDERED checklist/u);
  assert.match(executor!.prompt, /execute ONLY the earliest incomplete step/u);
  assert.match(planner!.prompt, /answer slot is at \(0\.05, 0\.0, 0\.785\)/u);
  assert.match(planner!.prompt, /Release hover is z=0\.815/u);
  assert.match(planner!.prompt, /high safe bridge is z>=0\.905/u);
  assert.match(planner!.prompt, /solve_linear solves a\*x\+b=c/u);
  assert.match(executor!.prompt, /HIGH-SAFE CELL CONTRACT/u);
  assert.match(executor!.prompt, /above\(z\+0\.12\) -> locate -> grasp\(c\) -> close/u);
  assert.match(executor!.prompt, /over\(tz\+0\.12\) -> hover\(tz\+0\.03\) -> open/u);
  assert.match(executor!.prompt, /path="direct"/u);
  assert.match(executor!.prompt, /Successful math results:/u);
  assert.match(executor!.prompt, /Passed prechecks:/u);
  assert.match(executor!.prompt, /includes TARGET_GROUNDED/u);
  assert.match(executor!.prompt, /confirm found=true and ambiguous=false/u);
  assert.match(executor!.prompt, /FIRST action must be math_asset/u);
  assert.match(executor!.prompt, /never import robo/u);
  assert.match(executor!.prompt, /g\.holding and g\.width_m/u);
  assert.match(executor!.prompt, /no robo\.get_gripper_state/u);
  assert.match(executor!.prompt, /no g\.get\(\.\.\.\)/u);
});

test("Phase2: math-hybrid cells wait for successful exact evidence", async () => {
  const cell = JSON.stringify({ action: "cell", code: "robo.home('both')" });
  const math = JSON.stringify({
    action: "math_asset", assetId: "solve_linear", input: { a: 2, b: 1, c: 5 },
  });
  const finish = JSON.stringify({ action: "finish" });
  const unsolved = JSON.stringify({ action: "unsolved" });
  const { ports, calls } = portsFor({ executor: [cell, math, cell, finish] });
  let mathCalls = 0;
  ports.mathAsset = () => {
    mathCalls += 1;
    return { answer: { x: "2" }, evidence_tier: "EXACT_FOR_INPUT" };
  };
  const result = await runEmbodiedAgentLoop(
    "Solve 2*x + 1 = 5, then place the digit", "s-math-gate",
    { taskFamily: "solve_equation", seed: 0 }, ports,
  );
  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 1);
  assert.equal(mathCalls, 1);
  assert.ok(result.defects.some((defect) => defect.kind === "MATH_EVIDENCE_REQUIRED"));

  const failed = portsFor({ executor: [math, cell, unsolved] });
  failed.ports.mathAsset = () => ({ status: "ERROR", error: "invalid equation" });
  const failedResult = await runEmbodiedAgentLoop(
    "Solve 2*x + 1 = 5, then place the digit", "s-math-gate-error",
    { taskFamily: "solve_equation", seed: 0 }, failed.ports,
  );
  assert.equal(failedResult.status, "WITHHELD");
  assert.equal(failed.calls.cells, 0);
});

test("Gate2 happy path: precheck -> cell -> verified finish with RSI distill", async () => {
  const { ports, calls } = portsFor({});
  const result = await runEmbodiedAgentLoop("stack the blocks", "s1", { distillOnSuccess: true }, ports);
  assert.equal(result.status, "SOLVED");
  assert.equal(result.strictAcceptance, "PERFORMED");
  assert.equal(result.openObligations.length, 0);
  assert.equal(calls.cells, 1);
  assert.equal(calls.prechecks, 1);
  const kinds = kindsOf(result);
  for (const kind of ["CONTRACT", "R0_REVIEW", "KINEMATIC_CHECK", "PYTHON_CELL", "MOTION_RECEIPT", "RSI_DISTILL", "FINAL"]) {
    assert.ok(kinds.includes(kind), kind);
  }
  assert.equal(kinds.filter((kind) => kind === "R0_REVIEW").length, 3);
});

test("Gate2 R0 rejects a table-collision plan and admits the revised contract", async () => {
  const { ports } = portsFor({
    r0: (role, revision) => (role === "KINEMATIC_SAFETY" && revision === 0 ? "VERDICT: ISSUES\npitch 90 collides with the table" : "VERDICT: PASS"),
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s2", {}, ports);
  assert.equal(result.r0Revisions, 1);
  assert.ok(kindsOf(result).includes("CONTRACT_REVISED"));
  const rejectedReview = result.sessionLog.events().find(
    (event: any) => event.kind === "R0_REVIEW" && event.data.verdict === "ISSUES",
  );
  assert.match(String(rejectedReview!.data.feedback), /pitch 90 collides with the table/u);
  assert.equal(result.status, "SOLVED");
});

test("Gate2 unresolved R0 issues withhold without any physical execution", async () => {
  const { ports, calls } = portsFor({ r0: () => "VERDICT: ISSUES\nunsafe plan" });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s3", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.strictAcceptance, "NOT_PERFORMED");
  assert.equal(calls.cells, 0);
  assert.equal(calls.prechecks, 0);
});

test("Gate2 IK failure: identical-parameter repair is rejected before execution", async () => {
  const { ports, calls } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "left", target_xyz: [0, 0, 0.8], pitch: 90 }),
      JSON.stringify({ action: "cell", code: "x=1", repair: { witness: "ik_error@wp3", changedVariables: [] } }),
      JSON.stringify({ action: "cell", code: "x=1", repair: { witness: "ik_error@wp3", changedVariables: ["pitch"] } }),
      JSON.stringify({ action: "finish" }),
    ],
    precheck: () => ({ ok: false, reachable: false, reason: "ik_unreachable" }),
  });
  const result = await runEmbodiedAgentLoop("insert the peg", "s4", {}, ports);
  assert.equal(calls.cells, 1, "the rejected repair must never execute");
  const repairEvents = result.sessionLog.events().filter((event: any) => event.kind === "REPAIR");
  assert.equal(repairEvents[0]!.data.admitted, false);
  assert.equal(repairEvents[1]!.data.admitted, true);
  assert.ok(result.defects.some((defect) => defect.kind === "IK_UNREACHABLE"));
});

test("Gate2 missing home(both) forces WITHHELD even when the model claims success", async () => {
  const { ports } = portsFor({
    executor: [JSON.stringify({ action: "finish" })],
    verify: () => ({
      results: [{ obligation_id: "ARMS_HOMED", closed: false }],
      open_obligations: ["ARMS_HOMED"], judge: { solved: false },
    }),
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s5", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.strictAcceptance, "NOT_PERFORMED");
  assert.deepEqual(result.openObligations, ["ARMS_HOMED"]);
});

test("Gate2 disconnect latches OUTCOME_UNKNOWN and forbids replay (R-3)", async () => {
  const { ports, calls } = portsFor({
    executor: [
      JSON.stringify({ action: "cell", code: "step1" }),
      JSON.stringify({ action: "cell", code: "step2-must-not-run" }),
      JSON.stringify({ action: "finish" }),
    ],
    cell: () => ({ ...CELL_OK, outcome: "OUTCOME_UNKNOWN", solved: false }),
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s6", {}, ports);
  assert.equal(calls.cells, 1, "no stateful replay after OUTCOME_UNKNOWN");
  assert.equal(result.outcomeUnknown, true);
  assert.equal(result.status, "WITHHELD");
  assert.ok(result.defects.some((defect) => defect.kind === "BUDGET_OVERRUN"));
  const final = result.sessionLog.events().at(-1)!;
  assert.equal(final.data.outcomeUnknown, true);
});

test("Gate2 session log chain is present on every embodied event", async () => {
  const { ports } = portsFor({});
  const result = await runEmbodiedAgentLoop("stack the blocks", "s7", {}, ports);
  const events = result.sessionLog.events();
  assert.ok(events.length > 5);
  for (const event of events) {
    assert.match(String(event.data.__chain), /^[0-9a-f]{64}$/u);
  }
});

test("Stage1: executor sees last_verify digest and converges to finish (no verify-spin)", async () => {
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "cell", code: "robo.home('both')" }),
      JSON.stringify({ action: "verify" }),
      JSON.stringify({ action: "finish", status: "success" }),
    ],
  });
  const contexts: any[] = [];
  const originalGenerate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") contexts.push(request.context);
    return originalGenerate(request);
  };
  let verifyCalls = 0;
  const originalVerify = ports.verifyScene;
  ports.verifyScene = (input) => {
    verifyCalls += 1;
    return { ...(originalVerify(input) as any), backend_tier: "tier2_mujoco" };
  };
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-last-verify", {}, ports);
  assert.equal(result.status, "SOLVED");
  // Exactly one model-issued verify plus the finish-time authoritative re-check.
  assert.equal(verifyCalls, 2);
  const last = contexts.at(-1)!;
  assert.equal(last.last_verify.solved, true);
  assert.deepEqual(last.last_verify.open_obligations, []);
  assert.equal(last.last_verify.consecutive_verifies, 1);
  assert.equal(result.backendTier, "tier2_mujoco");
});

test("Stage1: unparseable action is retried with feedback, then recovers", async () => {
  const { ports } = portsFor({
    executor: [
      "garbage without json",
      JSON.stringify({ action: "cell", code: "robo.home('both')" }),
      JSON.stringify({ action: "finish" }),
    ],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-parse-retry", {}, ports);
  assert.equal(result.status, "SOLVED");
  const parseEvents = result.sessionLog.events().filter((event: any) => event.kind === "ACTION_PARSE_FAILED");
  assert.equal(parseEvents.length, 1);
  assert.equal(result.defects.some((defect) => defect.kind === "SANDBOX_POLICY_VIOLATION"), false);
});

test("Stage1: three unparseable replies fail closed without physical execution", async () => {
  const { ports, calls } = portsFor({ executor: ["not json at all"] });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-parse-dead", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(calls.cells, 0);
  assert.equal(result.sessionLog.events().filter((event: any) => event.kind === "ACTION_PARSE_FAILED").length, 3);
  assert.ok(result.defects.some((defect) => defect.kind === "SANDBOX_POLICY_VIOLATION"));
});

test("Stage1: fenced JSON and literal newlines inside cell code are tolerated", async () => {
  const fenced = "```json\n" + JSON.stringify({ action: "cell", code: "robo.home('both')" }) + "\n```\n接下来继续执行";
  const literalNewline = '{"action":"cell","code":"a = 1\nb = 2\nrobo.home(\'both\')"}';
  const { ports, calls } = portsFor({
    executor: [fenced, literalNewline, JSON.stringify({ action: "finish" })],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-parse-tolerant", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 2);
  assert.equal(result.sessionLog.events().filter((event: any) => event.kind === "ACTION_PARSE_FAILED").length, 0);
});

test("Phase2: UNKNOWN stops immediately and exhausted executor truncation retries stay fail-closed", async () => {
  for (const scenario of [
    { failRole: "SCENE_GROUNDING", status: "UNKNOWN", expectedCalls: 2, expectedUnknown: true },
    { failRole: "executor", status: "TRUNCATED", expectedCalls: 7, expectedUnknown: false },
  ] as const) {
    const { ports, calls } = portsFor({});
    let modelCalls = 0;
    ports.generate = ({ role }) => {
      modelCalls += 1;
      if (role === scenario.failRole) return { text: "incomplete", transportStatus: scenario.status };
      return { text: role === "planner" ? "safe plan" : "VERDICT: PASS" };
    };
    const result = await runEmbodiedAgentLoop("stack the blocks", `s-transport-${scenario.failRole}`, {}, ports);
    assert.equal(result.status, "WITHHELD");
    assert.equal(result.outcomeUnknown, scenario.expectedUnknown);
    assert.equal(modelCalls, scenario.expectedCalls);
    assert.equal(calls.cells, 0);
    assert.equal(calls.prechecks, 0);
    assert.ok(result.defects.some((defect) => defect.kind === "MODEL_TRANSPORT_NOT_COMPLETE"));
  }
});

test("Phase2: identical math asset calls reuse exact evidence and stop after two repeats", async () => {
  const action = JSON.stringify({ action: "math_asset", assetId: "solve_linear", input: { a: 2, b: 1, c: 5 } });
  const { ports } = portsFor({ executor: [action, action, action, JSON.stringify({ action: "unsolved" })] });
  let mathCalls = 0;
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };
  ports.mathAsset = () => {
    mathCalls += 1;
    return { answer: { x: "2" }, evidence_tier: "EXACT_FOR_INPUT" };
  };
  const result = await runEmbodiedAgentLoop("solve and place", "s-math-repeat", {}, ports);
  assert.equal(mathCalls, 1);
  assert.equal(result.status, "WITHHELD");
  assert.match(prompts[2]!, /Anti-spin read-only repeat: true/u);
  assert.match(prompts[2]!, /output\s+a physical cell now/iu);
  assert.match(prompts[2]!, /Successful math results: .*"x":"2"/u);
  assert.ok(result.defects.some((defect) => defect.kind === "MATH_ASSET_REPEATED"));
});

test("Phase2: precheck accepts the executor target alias as target_xyz", async () => {
  const { ports, calls } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "right", target: [0.1, 0.2, 0.8], pitch: 45 }),
      JSON.stringify({ action: "cell", code: "robo.home('both')" }),
      JSON.stringify({ action: "finish" }),
    ],
  });
  let seen: any = null;
  const executorPrompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") executorPrompts.push(request.prompt);
    return generate(request);
  };
  ports.precheck = (input) => {
    seen = input;
    return { reachable: true, collides: false, violations: [] };
  };
  const result = await runEmbodiedAgentLoop("pick and place", "s-target-alias", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.deepEqual(seen.target_xyz, [0.1, 0.2, 0.8]);
  assert.match(executorPrompts[1]!, /Last precheck cleared: true/u);
  assert.match(executorPrompts[1]!, /next action MUST be a cell/u);
  assert.match(executorPrompts[2]!, /Last precheck cleared: false/u);
  assert.equal(calls.cells, 1);
});

test("Phase2: repeated precheck injects anti-spin without any physical cell", async () => {
  const action = JSON.stringify({ action: "precheck", arm: "left", target: [0.1, 0.2, 0.8], pitch: 45 });
  const { ports, calls } = portsFor({ executor: [action, action, JSON.stringify({ action: "unsolved" })] });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };
  const result = await runEmbodiedAgentLoop("pick and place", "s-precheck-antispin", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.equal(calls.prechecks, 1, "the second identical precheck is cached and not dispatched");
  assert.equal(calls.cells, 0);
  assert.match(prompts[2]!, /Anti-spin read-only repeat: true/u);
  assert.match(prompts[2]!, /output\s+a physical cell now/iu);
  assert.match(prompts[2]!, /Passed prechecks: .*0\.1,0\.2,0\.8/u);
});

test("Phase2: precheck resolves a unique observed object name without hardcoding targets", async () => {
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "left", target: "digit 2", pitch: 45 }),
      JSON.stringify({ action: "finish" }),
    ],
  });
  ports.observe = () => ({
    scene_summary: [
      { object_id: "digit 1", xyz: [0.1, 0.1, 0.8] },
      { object_id: "digit 2", xyz: [-0.0079, 0.0863, 0.785] },
    ],
  });
  let seen: any = null;
  ports.precheck = (input) => {
    seen = input;
    return { reachable: true, collides: false, violations: [] };
  };
  const result = await runEmbodiedAgentLoop("solve and place", "s-target-name", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.deepEqual(seen.target_xyz, [-0.0079, 0.0863, 0.785]);
});

test("Phase1: math_asset action is executed but never closes physical duties", async () => {
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "math_asset", assetId: "solve_linear", input: { a: 2, b: 1, c: 5 } }),
      JSON.stringify({ action: "cell", code: "robo.home('both')" }),
      JSON.stringify({ action: "finish" }),
    ],
  });
  let mathCalls = 0;
  const executorPrompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") executorPrompts.push(request.prompt);
    return generate(request);
  };
  ports.mathAsset = (input) => {
    mathCalls += 1;
    assert.equal(input.assetId, "solve_linear");
    return { status: "OK", result: { x: 2 } };
  };
  const result = await runEmbodiedAgentLoop("solve the equation and place the digit", "s-math", {}, ports);
  assert.equal(mathCalls, 1);
  assert.equal(result.status, "SOLVED");
  assert.match(executorPrompts[1]!, /Exact math evidence ready: true/u);
  assert.match(executorPrompts[1]!, /math_asset is FORBIDDEN/u);
  assert.ok(kindsOf(result).includes("MATH_ASSET"));
});

test("Phase1: certified RSI reuse solves with zero planner or executor calls", async () => {
  const { ports, calls } = portsFor({});
  let modelCalls = 0;
  ports.generate = () => {
    modelCalls += 1;
    return { text: "VERDICT: PASS" };
  };
  ports.tryRsiReuse = () => ({
    solved: true,
    backend_tier: "tier2_libero_mujoco",
    verification: VERIFY_OK,
    cell_history: ["run(robo)"],
  });
  const result = await runEmbodiedAgentLoop("pick and place", "s-reuse", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 0);
  assert.equal(modelCalls, 0);
  assert.deepEqual(result.cellHistory, ["run(robo)"]);
  assert.ok(kindsOf(result).includes("RSI_REUSE"));
  assert.equal(result.backendTier, "tier2_libero_mujoco");
});

test("Phase2: a certified RSI skill larger than 1200 bytes is reused intact", async () => {
  const { ports, calls } = portsFor({});
  let modelCalls = 0;
  ports.generate = () => {
    modelCalls += 1;
    return { text: "VERDICT: PASS" };
  };
  const certifiedSkill = `# ${"x".repeat(2500)}\nrun(robo)`;
  ports.tryRsiReuse = () => ({
    solved: true,
    backend_tier: "tier2_mujoco",
    verification: VERIFY_OK,
    cell_history: [certifiedSkill],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-reuse-2500", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.equal(modelCalls, 0);
  assert.equal(calls.cells, 0);
  assert.deepEqual(result.cellHistory, [certifiedSkill]);
});

test("Phase1: a repair introducing a new collision is rejected from real child defects", async () => {
  const repair = { witness: "ik failure", changedVariables: ["pitch"] };
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "left", target_xyz: [0, 0, 0.8], pitch: 90 }),
      JSON.stringify({ action: "cell", code: "risky", repair }),
      JSON.stringify({ action: "finish" }),
    ],
    precheck: () => ({ ok: false, reachable: false, reason: "ik_unreachable" }),
    cell: () => ({ ...CELL_OK, collides: true }),
  });
  const result = await runEmbodiedAgentLoop("insert the peg", "s-hazard", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.ok(result.defects.some((defect) => defect.kind === "REPAIR_HAZARD_REJECTED"));
});

test("Phase1: a repair repeating an existing collision kind is still rejected", async () => {
  const repair = { witness: "prior collision", changedVariables: ["pitch"] };
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "left", target_xyz: [0, 0, 0.8], pitch: 90 }),
      JSON.stringify({ action: "cell", code: "risky", repair }),
      JSON.stringify({ action: "finish" }),
    ],
    precheck: () => ({ reachable: true, collides: true, violations: ["table"] }),
    cell: () => ({ ...CELL_OK, collides: true }),
  });
  const result = await runEmbodiedAgentLoop("insert the peg", "s-repeat-hazard", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.ok(result.defects.some((defect) => defect.kind === "REPAIR_HAZARD_REJECTED"));
});

test("Phase1: RSI reuse OUTCOME_UNKNOWN withholds before planning or replay", async () => {
  const { ports, calls } = portsFor({});
  let modelCalls = 0;
  ports.generate = () => {
    modelCalls += 1;
    return { text: "VERDICT: PASS" };
  };
  ports.tryRsiReuse = () => ({
    solved: false,
    outcome: "OUTCOME_UNKNOWN",
    cell_history: ["run(robo)"],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-reuse-unknown", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.outcomeUnknown, true);
  assert.equal(modelCalls, 0);
  assert.equal(calls.cells, 0);
});

test("Phase1: nested RSI verification OUTCOME_UNKNOWN cannot produce SOLVED", async () => {
  const { ports, calls } = portsFor({});
  let modelCalls = 0;
  ports.generate = () => {
    modelCalls += 1;
    return { text: "VERDICT: PASS" };
  };
  ports.tryRsiReuse = () => ({
    solved: true,
    verification: { ...VERIFY_OK, outcome: "OUTCOME_UNKNOWN" },
    cell_history: ["run(robo)"],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-reuse-nested-unknown", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.outcomeUnknown, true);
  assert.equal(modelCalls, 0);
  assert.equal(calls.cells, 0);
});

test("Phase1: precheck OUTCOME_UNKNOWN stops before any cell", async () => {
  const { ports, calls } = portsFor({
    executor: [
      JSON.stringify({ action: "precheck", arm: "left", target_xyz: [0, 0, 0.8] }),
      JSON.stringify({ action: "cell", code: "must-not-run" }),
    ],
    precheck: () => ({ outcome: "OUTCOME_UNKNOWN" }),
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-precheck-unknown", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.outcomeUnknown, true);
  assert.equal(calls.cells, 0);
});

test("Phase1: verify OUTCOME_UNKNOWN cannot be promoted by a solved judge field", async () => {
  const { ports } = portsFor({
    executor: [JSON.stringify({ action: "verify" }), JSON.stringify({ action: "finish" })],
    verify: () => ({ ...VERIFY_OK, outcome: "OUTCOME_UNKNOWN" }),
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-verify-unknown", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(result.outcomeUnknown, true);
  assert.equal(result.strictAcceptance, "NOT_PERFORMED");
});

test("Phase1: oversized cells are rejected before execution and never enter history", async () => {
  const oversized = "x".repeat(1201);
  const { ports, calls } = portsFor({
    executor: [JSON.stringify({ action: "cell", code: oversized }), JSON.stringify({ action: "unsolved" })],
  });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-oversized", {}, ports);
  assert.equal(result.status, "WITHHELD");
  assert.equal(calls.cells, 0);
  assert.deepEqual(result.cellHistory, []);
  assert.ok(result.defects.some((defect) => defect.kind === "SANDBOX_POLICY_VIOLATION"));
});

test("Phase1: complete cell history survives for deterministic video replay", async () => {
  const longCode = "# " + "x".repeat(900) + "\nrobo.home('both')";
  const { ports, calls } = portsFor({ executor: [JSON.stringify({ action: "cell", code: longCode }), JSON.stringify({ action: "finish" })] });
  const result = await runEmbodiedAgentLoop("stack the blocks", "s-history", {}, ports);
  assert.deepEqual(result.cellHistory, [longCode]);
  assert.equal(calls.cells, 1);
});

test("Phase2: M1 retries truncation twice and a truncated R0 role becomes ISSUES", async () => {
  const { ports, calls } = portsFor({});
  let initialAttempts = 0;
  let revisionAttempts = 0;
  const initialPrompts: string[] = [];
  const revisionPrompts: string[] = [];
  ports.generate = ({ role, context, prompt }) => {
    const revision = (context as any)?.revision ?? 0;
    if (role === "planner" && revision === 0) {
      initialAttempts += 1;
      initialPrompts.push(prompt);
      if (initialAttempts <= 2) return { text: "partial plan", transportStatus: "TRUNCATED" };
    }
    if (role === "SCENE_GROUNDING" && revision === 0) {
      return { text: "partial review", transportStatus: "TRUNCATED" };
    }
    if (role === "planner" && revision === 1) {
      revisionAttempts += 1;
      revisionPrompts.push(prompt);
      if (revisionAttempts === 1) return { text: "partial revision", transportStatus: "TRUNCATED" };
    }
    if (role === "executor") return { text: JSON.stringify({ action: "unsolved" }) };
    return { text: role === "planner" ? "safe plan" : "VERDICT: PASS" };
  };

  const result = await runEmbodiedAgentLoop("stack the blocks", "s-truncated-plan-r0", {}, ports);

  assert.equal(initialAttempts, 3, "initial M1 gets at most two fresh retries");
  assert.equal(revisionAttempts, 2, "R0 revision planning gets its own bounded retries");
  assert.doesNotMatch(initialPrompts[0]!, /Previous response was truncated/u);
  assert.match(initialPrompts[1]!, /Return only the concise final plan now/u);
  assert.match(revisionPrompts[1]!, /Return only the concise final plan now/u);
  const rejected = result.sessionLog.events().find((event: any) =>
    event.kind === "R0_REVIEW" && event.data.role === "SCENE_GROUNDING" && event.data.revision === 0);
  assert.equal(rejected!.data.verdict, "ISSUES");
  assert.match(String(rejected!.data.feedback), /Review response was truncated/u);
  assert.equal(result.r0Revisions, 1);
  assert.equal(result.defects.some((defect) => defect.kind === "MODEL_TRANSPORT_NOT_COMPLETE"), false);
  assert.equal(calls.cells, 0);
  assert.equal(calls.prechecks, 0);
});

test("Phase2: executor truncation retries with fresh direct-output prompts before recovery", async () => {
  const { ports, calls } = portsFor({});
  let executorAttempts = 0;
  const executorPrompts: string[] = [];
  ports.generate = ({ role, prompt }) => {
    if (role === "executor") {
      executorAttempts += 1;
      executorPrompts.push(prompt);
      if (executorAttempts <= 2) return { text: '{"action":', transportStatus: "TRUNCATED" };
      return { text: JSON.stringify({ action: "unsolved" }) };
    }
    return { text: role === "planner" ? "safe plan" : "VERDICT: PASS" };
  };

  const result = await runEmbodiedAgentLoop("stack the blocks", "s-truncated-executor-recovery", {}, ports);

  assert.equal(executorAttempts, 3);
  assert.match(executorPrompts[1]!, /Output ONE compact JSON action only/u);
  assert.match(executorPrompts[2]!, /no reasoning, markdown or prose/u);
  assert.equal(result.sessionLog.events().filter((event: any) =>
    event.kind === "TRUNCATION" && event.data.role === "executor").length, 2);
  assert.equal(result.defects.some((defect) => defect.kind === "MODEL_TRANSPORT_NOT_COMPLETE"), false);
  assert.equal(calls.cells, 0, "truncated partial JSON never dispatches a physical action");
  assert.equal(calls.prechecks, 0);
});

test("Phase2: initial M1 truncation is withheld after exactly two retries", async () => {
  const { ports, calls } = portsFor({});
  let plannerAttempts = 0;
  let r0Calls = 0;
  ports.generate = ({ role }) => {
    if (role === "planner") {
      plannerAttempts += 1;
      return { text: "incomplete", transportStatus: "TRUNCATED" };
    }
    r0Calls += 1;
    return { text: "VERDICT: PASS" };
  };

  const result = await runEmbodiedAgentLoop("stack the blocks", "s-truncated-planner-dead", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.equal(result.outcomeUnknown, false);
  assert.equal(plannerAttempts, 3);
  assert.equal(r0Calls, 0);
  assert.equal(calls.cells, 0);
  assert.equal(calls.prechecks, 0);
  assert.ok(result.defects.some((defect) =>
    defect.kind === "MODEL_TRANSPORT_NOT_COMPLETE" && defect.detail === "planner:TRUNCATED"));
});

test("Phase2: duplicate cell is not replayed and a distinct cell recovers progress", async () => {
  const locate = JSON.stringify({ action: "cell", code: "print(robo.locate('target').center_xyz)" });
  const home = JSON.stringify({ action: "cell", code: "robo.home('both')" });
  const { ports, calls } = portsFor({
    executor: [locate, locate, home, JSON.stringify({ action: "finish" })],
    cell: () => ({ ...CELL_OK, env_steps: 0, solved: false }),
  });
  const executorPrompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") executorPrompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("pick and place", "s-duplicate-recovery", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 2, "only the original and the distinct cell execute");
  assert.deepEqual(result.cellHistory, [
    "print(robo.locate('target').center_xyz)", "robo.home('both')",
  ]);
  assert.equal(result.sessionLog.events().filter((event: any) =>
    event.kind === "CELL_DUPLICATE_REJECTED").length, 1);
  assert.match(executorPrompts[2]!, /Last cell env_steps: 0/u);
  assert.match(executorPrompts[2]!, /No environment steps occurred and no physical state changed/u);
  assert.match(executorPrompts[2]!, /next DISTINCT cell must open the gripper and move_to/u);
});

test("Phase2: consecutive duplicate cells exhaust without a second physical execution", async () => {
  const locate = JSON.stringify({ action: "cell", code: "print(robo.locate('target').center_xyz)" });
  const { ports, calls } = portsFor({
    executor: [locate],
    cell: () => ({ ...CELL_OK, env_steps: 0, solved: false }),
  });

  const result = await runEmbodiedAgentLoop("pick and place", "s-duplicate-dead", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.equal(calls.cells, 1);
  assert.equal(result.cellHistory.length, 1);
  assert.equal(result.sessionLog.events().filter((event: any) =>
    event.kind === "CELL_DUPLICATE_REJECTED").length, 2);
  assert.ok(result.defects.some((defect) =>
    defect.kind === "SANDBOX_POLICY_VIOLATION" && defect.detail === "repeated cell made no distinct progress"));
});

test("Phase2: release after real gripper evidence requires verification before new grasp", async () => {
  const grasp = JSON.stringify({ action: "cell", code: "grasp" });
  const release = JSON.stringify({ action: "cell", code: "release" });
  const { ports, calls } = portsFor({
    executor: [
      grasp,
      release,
      JSON.stringify({ action: "cell", code: "forbidden-new-grasp" }),
      JSON.stringify({ action: "verify" }),
      JSON.stringify({ action: "finish" }),
    ],
    cell: (input) => ({
      ...CELL_OK,
      gripper_state: {
        left: {
          holding: input.code === "grasp" ? "target" : null,
          width_m: input.code === "grasp" ? 0.05 : 0,
        },
      },
    }),
  });
  const executorPrompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") executorPrompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("pick and place", "s-release-verify", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 2, "the new grasp before verify is never executed");
  assert.match(executorPrompts[2]!, /Release after confirmed grasp: true/u);
  assert.match(executorPrompts[2]!, /next action MUST be verify/u);
  assert.match(executorPrompts[3]!, /Release after confirmed grasp: true/u);
  assert.match(executorPrompts[4]!, /Release after confirmed grasp: false/u);
});

test("Phase2: ordered plan cursor advances only after successful real operations", async () => {
  const plan = [
    "1. zygos_math_asset solve_linear",
    "2. robo.locate(\"target\") in a cell",
    "3. robo.move_to([0,0,0.8], arm=\"left\") in a cell",
  ].join("\n");
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "math_asset", assetId: "solve_linear", input: { a: 1, b: 0, c: 5 } }),
      JSON.stringify({ action: "cell", code: "locate" }),
      JSON.stringify({ action: "cell", code: "move" }),
      JSON.stringify({ action: "finish" }),
    ],
    cell: (input) => ({
      ...CELL_OK,
      solved: false,
      operations: [input.code === "locate" ? {
        tool: "locate", ok: true, kwargs: { text: "target" },
        summary: { found: true, ambiguous: false }, outcome: null,
      } : {
        tool: "move_to", ok: true, kwargs: { xyz: [0, 0, 0.8], arm: "left" },
        summary: { ok: true }, outcome: null,
      }],
    }),
  });
  ports.mathAsset = () => ({ answer: { x: "5" }, evidence_tier: "EXACT_FOR_INPUT" });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "planner") return { text: plan };
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("solve and place", "s-plan-cursor", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.match(prompts[0]!, /Current ordered plan step 1\/3: zygos_math_asset/u);
  assert.match(prompts[1]!, /Current ordered plan step 2\/3: robo\.locate/u);
  assert.match(prompts[2]!, /Current ordered plan step 3\/3: robo\.move_to/u);
});

test("Phase2: failed locate does not advance the ordered plan cursor", async () => {
  const plan = "1. robo.locate(\"target\") in a cell";
  const { ports } = portsFor({
    executor: [JSON.stringify({ action: "cell", code: "locate" }), JSON.stringify({ action: "unsolved" })],
    cell: () => ({
      ...CELL_OK,
      solved: false,
      operations: [{
        tool: "locate", ok: true, kwargs: { text: "target" },
        summary: { found: false, ambiguous: false }, outcome: null,
      }],
    }),
  });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "planner") return { text: plan };
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("pick and place", "s-plan-cursor-fail", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.equal(prompts.length, 2);
  assert.match(prompts[1]!, /Current ordered plan step 1\/1: robo\.locate/u);
});

test("Phase2: missing cell code gets an explicit schema error and can recover", async () => {
  const missing = JSON.stringify({
    action: "cell", operations: [{ op: "robo.home", args: ["both"] }],
  });
  const { ports, calls } = portsFor({
    executor: [missing, JSON.stringify({ action: "cell", code: "robo.home('both')" }), JSON.stringify({ action: "finish" })],
  });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("stack the blocks", "s-cell-code-required", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 1);
  assert.match(prompts[1]!, /cell_code_required/u);
  assert.match(prompts[1]!, /operations\[\] is only a receipt/u);
  assert.match(prompts[0]!, /Cell input is always/u);
});

test("Phase2: non-hybrid math assets are rejected without dispatch and can recover", async () => {
  const math = JSON.stringify({ action: "math_asset", assetId: "solve_linear", input: {} });
  const { ports, calls } = portsFor({
    executor: [math, JSON.stringify({ action: "cell", code: "robo.home('left')" }), JSON.stringify({ action: "finish" })],
  });
  let mathCalls = 0;
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };
  ports.mathAsset = () => {
    mathCalls += 1;
    return { answer: { x: "0" } };
  };

  const result = await runEmbodiedAgentLoop("pick up the cream cheese", "s-nonmath-asset", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.equal(mathCalls, 0);
  assert.equal(calls.cells, 1);
  assert.match(prompts[1]!, /math_asset_not_applicable/u);
  assert.ok(result.sessionLog.events().some((event: any) =>
    event.kind === "MATH_ASSET" && event.data.rejected === true && event.data.reason === "NOT_APPLICABLE"));
});

test("Phase2: rejected robo import produces actionable feedback for a distinct recovery cell", async () => {
  const invalid = JSON.stringify({ action: "cell", code: "import robo\nrobo.home('left')" });
  const { ports, calls } = portsFor({
    executor: [invalid, JSON.stringify({ action: "cell", code: "robo.home('left')" }), JSON.stringify({ action: "finish" })],
    cell: (input) => input.code.startsWith("import robo") ? {
      ...CELL_OK,
      env_steps: 0,
      solved: false,
      exception: "ImportError: module 'robo' is not available inside the policy sandbox",
      sandbox_flags: ["import:robo"],
    } : { ...CELL_OK },
  });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("pick and place", "s-import-feedback", {}, ports);

  assert.equal(result.status, "SOLVED");
  assert.equal(calls.cells, 2);
  assert.match(prompts[1]!, /Remove the import statement/u);
  assert.match(prompts[1]!, /submit a DISTINCT cell using robo\.\* directly/u);
});

test("Phase2: Franka profile keeps bounded two-segment cells through M1 revision and execution", async () => {
  const { ports } = portsFor({
    executor: [JSON.stringify({ action: "unsolved" })],
    r0: (role, revision) => role === "KINEMATIC_SAFETY" && revision === 0
      ? "VERDICT: ISSUES\nsplit the overloaded cell"
      : "VERDICT: PASS",
  });
  ports.observe = () => ({
    scene_summary: [],
    task_instruction: "Pick the cream cheese and place it in the basket",
    backend_tier: "tier2_libero_mujoco",
    backend_profile: { arm_mode: "single" },
  });
  const requests: { role: string; prompt: string }[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    requests.push({ role: request.role, prompt: request.prompt });
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("pick and place", "s-franka-atomic", {}, ports);

  assert.equal(result.status, "WITHHELD");
  const planners = requests.filter((request) => request.role === "planner");
  assert.equal(planners.length, 2);
  for (const request of planners) {
    assert.match(request.prompt, /LIBERO CELL TIMING CONTRACT/u);
    assert.match(request.prompt, /AT MOST ONE move_to/u);
    assert.match(request.prompt, /current-to-target distance <=0\.44 m/u);
    assert.match(request.prompt, /at most two <=0\.22 m segments/u);
  }
  const executor = requests.find((request) => request.role === "executor");
  assert.match(executor!.prompt, /may combine locate or set_gripper/u);
  assert.match(executor!.prompt, /use its current center_xyz immediately/u);
  assert.match(executor!.prompt, /Never copy initialScene coordinates as literals/u);
  assert.match(executor!.prompt, /never close at a high-approach, lift, carry or container waypoint/u);
  assert.match(executor!.prompt, /terminal success\/solved, verify\/finish without another motion/u);
  assert.ok(executor!.prompt.includes("z=center_xyz[2]+0.14..0.16"));
  assert.doesNotMatch(executor!.prompt, /HIGH-SAFE CELL CONTRACT/u);
});

test("Phase2: segment feedback preserves the original destination across intermediate waypoints", async () => {
  const responses = [
    {
      ...CELL_OK,
      env_steps: 0,
      operations: [{ tool: "move_to", ok: true, summary: {
        ok: false, reason: "segment_required", target_xyz: [0.4, 0, 0.16],
        next_waypoint_xyz: [0.21, 0, 0.16],
      } }],
    },
    {
      ...CELL_OK,
      env_steps: 5,
      operations: [{ tool: "move_to", ok: true, summary: {
        ok: true, target_xyz: [0.21, 0, 0.16], final_dist_m: 0.008,
      } }],
    },
    {
      ...CELL_OK,
      env_steps: 0,
      operations: [{ tool: "move_to", ok: true, summary: {
        ok: false, reason: "segment_required", target_xyz: [0.4, 0, 0.05],
        next_waypoint_xyz: [0.21, 0, 0.05],
      } }],
    },
  ];
  let cellIndex = 0;
  const { ports } = portsFor({
    executor: [
      JSON.stringify({ action: "cell", code: "robo.move_to([0.4,0,0.16],arm='left')" }),
      JSON.stringify({ action: "cell", code: "robo.move_to([0.21,0,0.16],arm='left')" }),
      JSON.stringify({ action: "cell", code: "robo.move_to([0.4,0,0.05],arm='left')" }),
      JSON.stringify({ action: "unsolved" }),
    ],
    cell: () => responses[Math.min(cellIndex++, responses.length - 1)]!,
  });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("place an object", "s-segment-target", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.match(prompts[1]!, /Pending motion target: \[0\.4,0,0\.16\]/u);
  assert.match(prompts[2]!, /Pending motion target: \[0\.4,0,0\.16\]; attempts=2/u);
  assert.match(prompts[2]!, /Do not change its height or return to earlier waypoints/u);
  assert.match(prompts[3]!, /Pending motion target: \[0\.4,0,0\.16\]/u);
  assert.doesNotMatch(prompts[3]!, /Pending motion target: \[0\.4,0,0\.05\]/u);
});

test("Phase2: accepted A-B-A motion emits waypoint oscillation feedback", async () => {
  const targets = [[0, 0, 0.16], [0.1, 0, 0.16], [0, 0, 0.16]];
  let cellIndex = 0;
  const { ports } = portsFor({
    executor: [
      ...targets.map((_, index) => JSON.stringify({ action: "cell", code: `robo.move_to(${index},arm='left')` })),
      JSON.stringify({ action: "unsolved" }),
    ],
    cell: () => {
      const target = targets[Math.min(cellIndex++, targets.length - 1)]!;
      return {
        ...CELL_OK,
        env_steps: 5,
        operations: [{ tool: "move_to", ok: true, summary: {
          ok: true, target_xyz: target, final_dist_m: 0.008,
        } }],
      };
    },
  });
  const prompts: string[] = [];
  const generate = ports.generate;
  ports.generate = (request) => {
    if (request.role === "executor") prompts.push(request.prompt);
    return generate(request);
  };

  const result = await runEmbodiedAgentLoop("place an object", "s-waypoint-oscillation", {}, ports);

  assert.equal(result.status, "WITHHELD");
  assert.match(prompts[3]!, /WAYPOINT_OSCILLATION/u);
  assert.match(prompts[3]!, /Stop reversing; keep the pending semantic destination fixed/u);
});
