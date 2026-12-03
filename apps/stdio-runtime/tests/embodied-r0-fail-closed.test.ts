/**
 * P0 third-round fail-closed tests for the Node production R0 verdict parser.
 *
 * The previous heuristic `reply.text.includes("ISSUES")` was fail-open: any
 * non-empty natural-language reply without the literal word "ISSUES" was
 * treated as PASS, including empty reviews or models that ignored the
 * structured output contract.  The fix replaces it with `parseR0Verdict`,
 * which only approves a fully structured first-line `VERDICT: PASS` and
 * treats everything else as ISSUES.
 *
 * These tests run against the TS production loop (`embodied-loop.ts`), not
 * only against a Python helper, so the fix is exercised on the real path.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { EMBODIED_OBLIGATION } from "@astra/protocol";
import { parseR0Verdict, runEmbodiedAgentLoop, type EmbodiedPorts } from "../src/embodied-loop.js";

// -- parseR0Verdict unit-level contract -------------------------------------

test("parseR0Verdict approves only a fully structured first-line VERDICT: PASS", () => {
  assert.equal(parseR0Verdict("VERDICT: PASS"), "PASS");
  assert.equal(parseR0Verdict("VERDICT: PASS\nLooks reasonable."), "PASS");
  assert.equal(parseR0Verdict("  VERDICT: PASS  \nJustification follows."), "PASS");
});

test("parseR0Verdict rejects an empty reply", () => {
  assert.equal(parseR0Verdict(""), "ISSUES");
  assert.equal(parseR0Verdict("   \n  \n"), "ISSUES");
});

test("parseR0Verdict rejects natural-language approval without a VERDICT line", () => {
  assert.equal(parseR0Verdict("The plan looks safe to me."), "ISSUES");
  assert.equal(parseR0Verdict("PASS"), "ISSUES");
  assert.equal(parseR0Verdict("PASS: the plan is fine"), "ISSUES");
});

test("parseR0Verdict rejects prefix pollution before VERDICT: PASS", () => {
  assert.equal(parseR0Verdict("Note: VERDICT: PASS"), "ISSUES");
  assert.equal(parseR0Verdict("OK. VERDICT: PASS"), "ISSUES");
  assert.equal(parseR0Verdict("Here is my review.\nVERDICT: PASS"), "ISSUES");
});

test("parseR0Verdict rejects extra text on the first verdict line", () => {
  assert.equal(parseR0Verdict("VERDICT: PASS extra"), "ISSUES");
  assert.equal(parseR0Verdict("VERDICT: PASS, with caveats"), "ISSUES");
  assert.equal(parseR0Verdict("VERDICT: PASS (tentative)"), "ISSUES");
});

test("parseR0Verdict treats a VERDICT: ISSUES first line as ISSUES", () => {
  assert.equal(parseR0Verdict("VERDICT: ISSUES"), "ISSUES");
  assert.equal(parseR0Verdict("VERDICT: ISSUES\npitch 90 collides"), "ISSUES");
});

test("parseR0Verdict rejects replies that contain ISSUES but lack a VERDICT line", () => {
  // The previous heuristic would have called these ISSUES for the wrong
  // reason; the structured parser must reject them too, but on the basis of
  // a missing VERDICT line, not on a substring match.
  assert.equal(parseR0Verdict("I found some ISSUES in the plan."), "ISSUES");
  assert.equal(parseR0Verdict("ISSUES"), "ISSUES");
});

// -- End-to-end: the TS production loop must not run a single cell ----------

interface R0Scenario {
  name: string;
  reply: string;
}

const FAIL_CLOSED_SCENARIOS: R0Scenario[] = [
  { name: "empty reply", reply: "" },
  { name: "natural-language approval", reply: "The plan looks safe to me." },
  { name: "prefix-polluted verdict", reply: "Note: VERDICT: PASS" },
  { name: "first line with trailing text", reply: "VERDICT: PASS extra" },
  { name: "free-form ISSUES without a VERDICT line", reply: "I found some ISSUES." },
];

function portsForR0Reply(reply: string) {
  const calls = { cells: 0, prechecks: 0 };
  const ports: EmbodiedPorts = {
    generate: ({ role }) => {
      if (role === "executor") {
        // If we ever get here, the R0 fail-closed gate has failed; make the
        // test fail loudly rather than silently letting a cell execute.
        return { text: JSON.stringify({ action: "finish" }) };
      }
      return { text: reply };
    },
    observe: () => ({}),
    precheck: () => {
      calls.prechecks += 1;
      return { reachable: true, collides: false, ok: true };
    },
    executeCell: () => {
      calls.cells += 1;
      return {
        stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
        primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
      };
    },
    verifyScene: () => ({
      results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
      open_obligations: [], judge: { solved: true },
    }) as any,
    distillSkill: () => ({ admitted: true, skill_sha256: "ab".repeat(32) }) as any,
  };
  return { ports, calls };
}

for (const scenario of FAIL_CLOSED_SCENARIOS) {
  test(`TS R0 fail-closed: ${scenario.name} -> WITHHELD, zero physical execution`, async () => {
    const { ports, calls } = portsForR0Reply(scenario.reply);
    const result = await runEmbodiedAgentLoop("stack the blocks", `r0-fc-${scenario.name}`, {}, ports);
    assert.equal(result.status, "WITHHELD");
    assert.equal(calls.cells, 0, "no physical cell may execute when R0 cannot be parsed");
    assert.equal(calls.prechecks, 0, "no precheck may run when R0 cannot be parsed");
    const final = result.sessionLog.events().find((e: any) => e.kind === "FINAL") as any;
    assert.ok(final, "a FINAL event must be emitted");
    // SessionLog.append(kind, data) stores the payload under `event.data`.
    assert.equal(final.data?.status, "WITHHELD");
    assert.match(final.data?.reason ?? "", /R0 safety issues unresolved/);
  });
}

test("TS R0 fail-closed: a fully structured VERDICT: PASS still lets the loop proceed", async () => {
  // Sanity: the parser must not be so strict that it blocks the legitimate
  // happy path.  All three reviewers return `VERDICT: PASS`; the executor
  // finishes immediately; the environment judge closes every obligation.
  const ports: EmbodiedPorts = {
    generate: ({ role }) => {
      if (role === "executor") return { text: JSON.stringify({ action: "finish" }) };
      return { text: "VERDICT: PASS" };
    },
    observe: () => ({}),
    precheck: () => ({ reachable: true, collides: false, ok: true }),
    executeCell: () => ({
      stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
      primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
    }),
    verifyScene: () => ({
      results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
      open_obligations: [], judge: { solved: true },
    }) as any,
    distillSkill: () => ({ admitted: true, skill_sha256: "ab".repeat(32) }) as any,
  };
  const result = await runEmbodiedAgentLoop("stack the blocks", "r0-fc-pass", {}, ports);
  assert.equal(result.status, "SOLVED");
});

// -- Stage 1: lastVerify digest + verify -> finish convergence ----------------

test("TS executor receives lastVerify with consecutiveVerifies and converges to finish", async () => {
  const executorTurns: Array<{ prompt: string; context: any }> = [];
  const script = [
    JSON.stringify({ action: "cell", code: "robo.home('both')" }),
    JSON.stringify({ action: "verify" }),
    JSON.stringify({ action: "verify" }),
    JSON.stringify({ action: "finish", status: "success" }),
  ];
  let verifyCalls = 0;
  const ports: EmbodiedPorts = {
    generate: ({ role, prompt, context }) => {
      if (role === "executor") {
        executorTurns.push({ prompt, context });
        return { text: script.length > 1 ? script.shift()! : script[0]! };
      }
      return { text: "VERDICT: PASS" };
    },
    observe: () => ({}),
    precheck: () => ({ reachable: true, collides: false, ok: true }),
    executeCell: () => ({
      stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
      primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
    }),
    verifyScene: () => {
      verifyCalls += 1;
      return {
        results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
        open_obligations: [], judge: { solved: true },
      } as any;
    },
    distillSkill: () => ({ admitted: true, skill_sha256: "ab".repeat(32) }) as any,
  };
  const result = await runEmbodiedAgentLoop("stack the blocks", "r0-last-verify", {}, ports);
  assert.equal(result.status, "SOLVED");
  // Two model-issued verifies + the finish-time authoritative re-check.
  assert.equal(verifyCalls, 3);
  // First executor turn: no verify yet -> null digest.
  assert.equal(executorTurns[0]!.context.lastVerify, null);
  // After the first verify: solved=true, no open obligations, spin count 1.
  assert.deepEqual(executorTurns[2]!.context.lastVerify, {
    solved: true, openObligations: [], consecutiveVerifies: 1,
  });
  // After the second verify the spin count is surfaced (2), and the prompt
  // carries the convergence rule so the model stops verifying and finishes.
  assert.equal(executorTurns[3]!.context.lastVerify.consecutiveVerifies, 2);
  assert.match(executorTurns[3]!.prompt, /DO NOT call verify again/);
  assert.match(executorTurns[3]!.prompt, /"action":"finish"/);
});

test("TS cell execution resets consecutiveVerifies (repair breaks the verify spin)", async () => {
  const executorTurns: Array<{ prompt: string; context: any }> = [];
  const script = [
    JSON.stringify({ action: "verify" }),
    JSON.stringify({ action: "cell", code: "robo.home('both')" }),
    JSON.stringify({ action: "verify" }),
    JSON.stringify({ action: "finish", status: "success" }),
  ];
  const ports: EmbodiedPorts = {
    generate: ({ role, prompt, context }) => {
      if (role === "executor") {
        executorTurns.push({ prompt, context });
        return { text: script.length > 1 ? script.shift()! : script[0]! };
      }
      return { text: "VERDICT: PASS" };
    },
    observe: () => ({}),
    precheck: () => ({ reachable: true, collides: false, ok: true }),
    executeCell: () => ({
      stdout: "", stderr: "", exception: null, refused: null, sandbox_flags: [],
      primitive_calls: 1, env_steps: 5, outcome: null, solved: true,
    }),
    verifyScene: () => ({
      results: EMBODIED_OBLIGATION.map((id) => ({ obligation_id: id, closed: true })),
      open_obligations: [], judge: { solved: true },
    }) as any,
    distillSkill: () => ({ admitted: true, skill_sha256: "ab".repeat(32) }) as any,
  };
  const result = await runEmbodiedAgentLoop("stack the blocks", "r0-verify-reset", {}, ports);
  assert.equal(result.status, "SOLVED");
  assert.equal(executorTurns[1]!.context.lastVerify.consecutiveVerifies, 1);
  // The repair cell between the verifies resets the spin counter.
  assert.equal(executorTurns[2]!.context.lastVerify.consecutiveVerifies, 0);
  assert.equal(executorTurns[3]!.context.lastVerify.consecutiveVerifies, 1);
});
