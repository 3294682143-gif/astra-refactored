import { test } from "node:test";
import assert from "node:assert/strict";
import { EMBODIED_OBLIGATION } from "@astra/protocol";
import { runEmbodiedAgentLoop, type EmbodiedPorts } from "../src/embodied-loop.js";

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
