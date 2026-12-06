/**
 * @astra/stdio-runtime — unified AgentLoop local Host flow (Node side).
 *
 * One synchronous frame handler drives the fixed phase machine
 * INIT -> READY -> SOLVING -> DONE/STOP. The three Host requests
 * (`host-1`/runtime.initialize, `host-2`/session.solve, `host-3`/session.stop)
 * are each accepted exactly once and only in the correct direction. While
 * `session.solve` is pending, the single `pending` slot serves the Node-to-Host
 * callbacks `model.generate`/`tool.execute`; a duplicate, mismatched or
 * out-of-phase frame fails closed. `runAgentLoop` is invoked exactly once and
 * its ports are the only model/effect entry points. No second parser, no
 * stdout logging, no private state on the wire.
 */

import {
  AGENT_HOST_VERSION,
  AGENT_HOST_V14_VERSION,
  ERROR_CODES,
  agentHostPayload,
  p2Snapshot,
  p4Hash,
  type AgentHostManifest,
  type AgentHostV14Manifest,
  type AgentHostMethod,
  type AgentHostV14Method,
  type AgentModelReceipt,
  type AgentModelRequest,
  type AgentAssetDescriptor,
  type AgentAssetRequest,
  type AgentPorts,
  type JsonRpcMessage,
  type P2MethodCatalog,
  type P3EffectReceipt,
  type P3EffectRequest,
  type MathAssetPortRequest,
  type MathAssetResult,
  MATH_ASSET_CATALOG_DIGEST,
} from "@astra/protocol";
import { p3EffectReceipt } from "@astra/math-gateway";
import { AGENT_MAX_METHOD_LOADS, p3MethodCatalog } from "@astra/runtime-core";
import { runAgentLoop } from "./agent-loop.js";
import {
  runEmbodiedAgentLoop,
  type EmbodiedPorts,
  type EmbodiedRunResult,
} from "./embodied-loop.js";

const MIN_REMAINING_MS = 25;
const HOST_INIT_ID = "host-1";
const HOST_SOLVE_ID = "host-2";
const HOST_STOP_ID = "host-3";
const PROFILE_ID = "math-agent-preview-v2";
// Hard caps for the explicit root budget. The budget is derived from the
// compiled task graph (one work unit per task, plus the review and slack) and
// clamped to these caps; they are upper bounds, not a per-problem default.
const MAX_MODEL_CALLS = 256;
const MAX_WORK_UNITS = 64;
const MAX_EFFECTS = 2;
const MAX_REVIEWS = 3;
const MAX_METHOD_LOADS = AGENT_MAX_METHOD_LOADS;
const MAX_REMAINING_MS = 3600000;
const HASH = /^[0-9a-f]{64}$/u;
const CATALOG_FRAME_ID = "node-catalog-1";

type Phase = "INIT" | "READY" | "SOLVING" | "DONE" | "STOP";

/** Transport surface injected by the entry point; no I/O lives in this file. */
export interface AgentHostIo {
  remainingMs(): number;
  tighten(ms: number): void;
  send(message: JsonRpcMessage, method: AgentHostMethod | AgentHostV14Method): void;
  stop(message: JsonRpcMessage): void;
  fail(error: unknown): never;
}

interface Pending {
  readonly id: string;
  readonly method: "model.generate" | "tool.execute" | "method.catalog" | "method.load" | "asset.scoped" | "math_asset.execute"
    | "embodied.observe" | "embodied.kinematic_precheck" | "embodied.cell_execute" | "embodied.verify_scene" | "embodied.distill_skill"
    | "embodied.try_rsi_reuse" | "embodied.math_asset";
  readonly resolve: (value: unknown) => void;
  readonly reject: (error: unknown) => void;
  readonly requestId?: string;
  readonly effectRequest?: P3EffectRequest;
}

function fail(code: string): never {
  throw new Error(code);
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function safeInt(value: unknown, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    fail(ERROR_CODES.FIELD_VALUE);
  }
  return value;
}

function boundedString(value: unknown, max: number): string {
  if (typeof value !== "string" || value.length === 0 || [...value].length > max) {
    fail(ERROR_CODES.FIELD_VALUE);
  }
  return value;
}

interface FrozenOptions {
  readonly maxModelCalls: number;
  readonly maxWorkUnits: number;
  readonly maxEffects: number;
  readonly maxReviews: number;
  readonly maxMethodLoads: number;
  readonly maxRepairs: number;
  readonly maxConsensus: number;
  readonly maxR0: number;
  readonly policy: "BEST_EFFORT" | "STRICT";
  readonly deriveBudget: boolean;
  /** v1.5 embodied: domain routing + optional embodied budget clamps & task context. */
  readonly domain?: "math" | "embodied";
  readonly embodiedBudget?: { maxCells?: number; maxPrechecks?: number; maxEnvSteps?: number };
  readonly taskFamily?: string;
  readonly seed?: number;
}

/** G7/PR7 Slice 7d: one authenticated resume SessionLog row (fixed shape). */
interface ResumeLogRow {
  readonly seq: number;
  readonly kind: string;
  readonly data: Readonly<Record<string, unknown>>;
}

const MAX_RESUME_EVENTS = 512;
const MAX_RESUME_KIND_CHARS = 64;

/**
 * Bounded shape check of the optional resume prefix. Absent stays `null`, so
 * the default path is byte-identical; a malformed prefix is a fixed failure.
 */
function checkedResumeLog(value: unknown): readonly ResumeLogRow[] | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (!Array.isArray(value) || value.length > MAX_RESUME_EVENTS) {
    fail(ERROR_CODES.FIELD_VALUE);
  }
  const out: ResumeLogRow[] = [];
  for (let index = 0; index < value.length; index += 1) {
    const row = value[index];
    if (!isPlainObject(row)) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const keys = Object.keys(row);
    if (keys.length !== 3 || !keys.includes("seq") || !keys.includes("kind") || !keys.includes("data")) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (row["seq"] !== index + 1) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const kind = row["kind"];
    if (typeof kind !== "string" || kind.length === 0 || kind.length > MAX_RESUME_KIND_CHARS) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (!isPlainObject(row["data"])) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    out.push({
      seq: index + 1,
      kind,
      data: p2Snapshot(row["data"]) as Readonly<Record<string, unknown>>,
    });
  }
  return Object.freeze(out);
}

/** Declared contract version of a resume checkpoint (1 or 2), or `null`. */
function checkedResumeVersion(value: unknown): number | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (typeof value !== "number" || !Number.isSafeInteger(value) || (value !== 1 && value !== 2)) {
    fail(ERROR_CODES.FIELD_VALUE);
  }
  return value;
}

export class AgentHostFlow {
  private readonly manifest: AgentHostManifest | AgentHostV14Manifest;
  private readonly io: AgentHostIo;
  private phase: Phase = "INIT";
  private sessionId: string | null = null;
  private pending: Pending | null = null;
  private effectAvailable = false;
  private methodAvailable = false;
  /** Stage D+: the Host advertised `AVAILABLE_BOUNDED` generated Python. */
  private exploreAvailable = false;
  private mathAssetAvailable = false;
  private mathAssetCalls = 0;
  private effectCalls = 0;
  private solveStarted = false;
  private stopSent = false;
  private catalogRead = false;
  private modelStarted = false;
  private options: FrozenOptions | null = null;
  private resumeSessionLog: readonly ResumeLogRow[] | null = null;
  private resumeContractVersion: number | null = null;

  constructor(manifest: AgentHostManifest | AgentHostV14Manifest, io: AgentHostIo) {
    const manifestVersion = String(manifest.protocolVersion);
    if (manifestVersion !== AGENT_HOST_VERSION
      && manifestVersion !== AGENT_HOST_V14_VERSION
      && manifestVersion !== "1.5-embodied-agentarts") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    this.manifest = manifest;
    this.io = io;
  }

  /** Synchronous frame entry point. Every rejection is a fixed code. */
  handle(message: JsonRpcMessage): void {
    try {
      if ("method" in message) {
        this.onRequest(message.id, message.method, message.params);
        return;
      }
      if ("result" in message) {
        this.onResult(message.id, message.result);
        return;
      }
      fail(ERROR_CODES.FIELD_VALUE);
    } catch (error) {
      this.io.fail(error);
    }
  }

  private onRequest(id: string, method: string, params: Record<string, unknown>): void {
    if (this.pending !== null) {
      // A second request while a Node-to-Host callback is still unanswered can
      // only mean the peer ignored the pending slot. The code names that case
      // instead of reporting a generic field failure.
      fail(ERROR_CODES.ILLEGAL_TRANSITION);
    }
    if (method === "runtime.initialize") {
      if (this.phase !== "INIT") {
        fail(ERROR_CODES.ILLEGAL_TRANSITION);
      }
      if (id !== HOST_INIT_ID) {
        fail(ERROR_CODES.FIELD_VALUE);
      }
      this.handleInitialize(id, params);
      return;
    }
    if (method === "session.solve") {
      if (this.phase !== "READY") {
        fail(ERROR_CODES.ILLEGAL_TRANSITION);
      }
      if (id !== HOST_SOLVE_ID) {
        fail(ERROR_CODES.FIELD_VALUE);
      }
      this.handleSolve(id, params);
      return;
    }
    if (method === "session.stop") {
      if (this.phase !== "DONE") {
        // e.g. a stop while `session.solve` is still running: the Host would
        // otherwise see a clean exit with no solve result at all.
        fail(ERROR_CODES.ILLEGAL_TRANSITION);
      }
      if (id !== HOST_STOP_ID) {
        fail(ERROR_CODES.FIELD_VALUE);
      }
      this.handleStop(id, params);
      return;
    }
    fail(ERROR_CODES.UNKNOWN_METHOD);
  }

  private onResult(id: string, result: Record<string, unknown>): void {
    const pending = this.pending;
    if (pending === null || id !== pending.id) {
      fail(ERROR_CODES.ID_MISMATCH);
    }
    if (pending.method === "model.generate") {
      if (this.phase !== "SOLVING") {
        fail(ERROR_CODES.FIELD_VALUE);
      }
      this.settleModel(pending, result);
      return;
    }
    if (this.phase !== "SOLVING") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (pending.method === "method.catalog") {
      this.settleCatalog(pending, result);
      return;
    }
    if (pending.method === "asset.scoped") {
      this.settleAsset(pending, result);
      return;
    }
    if (pending.method === "math_asset.execute") {
      this.settleMathAsset(pending, result);
      return;
    }
    if (pending.method.startsWith("embodied.")) {
      this.settleEmbodied(pending, result);
      return;
    }
    this.settleEffect(pending, result);
  }

  private handleInitialize(id: string, params: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "runtime.initialize", "params", params);
    const sessionId = boundedString(params["sessionId"], 128);
    const capabilities = params["capabilities"];
    if (!isPlainObject(capabilities)) {
      fail(ERROR_CODES.FIELD_TYPE);
    }
    const maxEffects = safeInt(params["maxEffects"], 0, MAX_EFFECTS);
    const maxModelCalls = safeInt(params["maxModelCalls"], 0, MAX_MODEL_CALLS);
    const maxWorkUnits = safeInt(params["maxWorkUnits"], 1, MAX_WORK_UNITS);
    const maxReviews = safeInt(params["maxReviews"], 0, MAX_REVIEWS);
    const maxMethodLoads = safeInt(params["maxMethodLoads"], 0, MAX_METHOD_LOADS);
    const isEmbodied = params["domain"] === "embodied";
    const maxRepairs = params["maxRepairs"] === undefined ? 0 : safeInt(params["maxRepairs"], 0, 3);
    const maxConsensus =
      params["maxConsensus"] === undefined ? 0 : safeInt(params["maxConsensus"], 0, 8);
    const maxR0 = params["maxR0"] === undefined ? 0 : safeInt(params["maxR0"], 0, isEmbodied ? 3 : 1);
    const embodiedBudget = isEmbodied
      ? {
          ...(params["maxCells"] !== undefined ? { maxCells: safeInt(params["maxCells"], 1, 40) } : {}),
          ...(params["maxPrechecks"] !== undefined ? { maxPrechecks: safeInt(params["maxPrechecks"], 0, 64) } : {}),
        }
      : undefined;
    const taskFamily = isEmbodied && params["taskFamily"] !== undefined
      ? boundedString(params["taskFamily"], 64)
      : undefined;
    const seed = isEmbodied && params["seed"] !== undefined
      ? safeInt(params["seed"], 0, 1_000_000)
      : undefined;
    const remainingMs = safeInt(params["remainingMs"], 1, MAX_REMAINING_MS);
    if (params["profileId"] !== PROFILE_ID) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (capabilities["modelGenerate"] !== "AVAILABLE") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    // Stage D+: `UNAVAILABLE` (the default) keeps the exploration action
    // refused; `AVAILABLE_BOUNDED` only enables that one controlled action. Any
    // other value is a fixed field failure.
    const generatedPython = capabilities["generatedPython"];
    if (generatedPython !== "UNAVAILABLE" && generatedPython !== "AVAILABLE_BOUNDED") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (capabilities["maxTokens"] !== 8192 || capabilities["maxTokensVerified"] !== false) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (capabilities["journal"] !== "IN_MEMORY_ONLY") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (capabilities["requireExplicitFinishForTools"] !== true) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const toolExecute = capabilities["toolExecute"];
    if (toolExecute !== "AVAILABLE" && toolExecute !== "UNAVAILABLE") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const methodLoad = capabilities["methodLoad"];
    if (methodLoad !== "AVAILABLE" && methodLoad !== "UNAVAILABLE") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const policy = params["policy"];
    if (policy !== "BEST_EFFORT" && policy !== "STRICT") {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    this.effectAvailable = toolExecute === "AVAILABLE" && maxEffects > 0;
    this.methodAvailable =
      methodLoad === "AVAILABLE" && maxMethodLoads > 0 && this.effectAvailable;
    // The exploration action needs both the advertised bounded capability and
    // the same effect port a tool action needs.
    this.exploreAvailable = generatedPython === "AVAILABLE_BOUNDED" && this.effectAvailable;
    const deriveBudget = params["deriveBudget"] === true;
    this.options = Object.freeze({
      maxModelCalls,
      maxWorkUnits,
      maxEffects: this.effectAvailable ? maxEffects : 0,
      maxReviews,
      maxMethodLoads: this.methodAvailable ? maxMethodLoads : 0,
      maxRepairs,
      maxConsensus,
      maxR0,
      policy,
      deriveBudget,
      domain: isEmbodied ? "embodied" : "math",
      ...(embodiedBudget ? { embodiedBudget } : {}),
      ...(taskFamily !== undefined ? { taskFamily } : {}),
      ...(seed !== undefined ? { seed } : {}),
    });
    this.sessionId = sessionId;
    this.io.tighten(remainingMs);
    this.phase = "READY";
    this.io.send(
      {
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: this.manifest.protocolVersion,
          sessionId,
          engine: "ts",
          mode: "TS_PREVIEW",
        },
      },
      "runtime.initialize",
    );
  }

  private async runEmbodiedSolve(id: string, problem: string): Promise<void> {
    const sessionId = this.sessionId;
    const options = this.options;
    if (sessionId === null || options === null) {
      this.io.fail(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    // v1.5 embodied: planner/reviewer text goes through model.generate; every
    // physical action goes through the embodied.* RPCs owned by the Python Host.
    const scopeId = p4Hash(`embodied-scope:${sessionId}`);
    const ports: EmbodiedPorts = {
      generate: async ({ role, prompt, context }) => {
        this.embodiedModelCalls += 1;
        const messages = [
          { role: "system" as const, content: prompt },
          { role: "user" as const, content: JSON.stringify(context) },
        ];
        const contextText = JSON.stringify(messages);
        const request: AgentModelRequest = {
          sessionId: this.sessionId ?? "",
          problemHash: p4Hash(problem),
          requestId: `model-${this.embodiedModelCalls}`,
          phase: role === "executor" ? "WORK" : "R0",
          taskId: "embodied-task",
          scopeId,
          messages,
          contextHash: p4Hash(contextText),
          contextBytes: Buffer.byteLength(contextText, "utf8"),
          remainingMs: Math.max(1, this.io.remainingMs()),
          maxTokens: 8192,
        };
        const receipt = await this.callModel(request);
        return { text: receipt.text, transportStatus: receipt.transportStatus };
      },
      observe: (input) => this.callEmbodied("embodied.observe", input as Record<string, unknown>),
      precheck: (input) => this.callEmbodied("embodied.kinematic_precheck", input as Record<string, unknown>),
      executeCell: (input) => this.callEmbodied("embodied.cell_execute", input as Record<string, unknown>),
      verifyScene: (input) => this.callEmbodied("embodied.verify_scene", input as Record<string, unknown>),
      distillSkill: (input) => this.callEmbodied("embodied.distill_skill", input as Record<string, unknown>),
      mathAsset: (input) => this.callEmbodied("embodied.math_asset", input as Record<string, unknown>),
      tryRsiReuse: (input) => this.callEmbodied("embodied.try_rsi_reuse", input as Record<string, unknown>),
    };
    let result: EmbodiedRunResult;
    try {
      result = await runEmbodiedAgentLoop(problem, sessionId, {
        budget: options.embodiedBudget ?? {},
        maxR0Revisions: options.maxR0 > 0 ? options.maxR0 : 1,
        distillOnSuccess: true,
        ...(options.taskFamily !== undefined ? { taskFamily: options.taskFamily } : {}),
        ...(options.seed !== undefined ? { seed: options.seed } : {}),
      }, ports);
    } catch (error) {
      this.io.fail(error);
      return;
    }
    this.phase = "DONE";
    const sessionLogRows = result.sessionLog.events().map((event) => ({
      seq: event.seq,
      kind: event.kind,
      data: event.data,
    }));
    const solved = result.status === "SOLVED";
    this.io.send(
      {
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: this.manifest.protocolVersion,
          sessionId,
          summary: {
            mode: "TS_PREVIEW",
            targetEnvironment: "TARGET_UNVERIFIED",
            sessionId,
            status: solved ? "candidate" : "unsolved",
            finalResponse: solved ? "SOLVED" : "Unsolved.",
            candidateVerified: false,
            strictAcceptance: "NOT_PERFORMED",
            policy: options.policy,
            reason: solved ? "BEST_EFFORT_CANDIDATE" : "NO_CANDIDATE",
            modelCalls: this.embodiedModelCalls,
            effectCalls: 0,
            workUnits: result.cells,
            reviewCalls: 0,
            repairCalls: 0,
            stopReason: result.outcomeUnknown ? "UNKNOWN" : "COMPLETE",
            catalogCalls: 0,
            methodLoads: 0,
            unresolvedObligations: [...result.openObligations],
          },
          candidateRequestId: null,
          trace: [],
          sessionLog: sessionLogRows,
          embodiedResult: {
            runStatus: result.status,
            strictAcceptance: result.strictAcceptance,
            openObligations: [...result.openObligations],
            cells: result.cells,
            prechecks: result.prechecks,
            r0Revisions: result.r0Revisions,
            outcomeUnknown: result.outcomeUnknown,
            backendTier: result.backendTier,
            cellHistory: [...result.cellHistory],
          },
        },
      },
      "session.solve",
    );
  }

  private handleSolve(id: string, params: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "session.solve", "params", params, this.sessionId ?? undefined);
    const problem = boundedString(params["problem"], 8192);
    const problemHash = params["problemHash"];
    if (typeof problemHash !== "string" || !HASH.test(problemHash)) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    if (problemHash !== p4Hash(problem)) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    // G7/PR7 Slice 7d: optional authenticated resume prefix; absent keys keep
    // the default path byte-identical.
    this.resumeSessionLog = checkedResumeLog(params["resumeSessionLog"]);
    this.resumeContractVersion = checkedResumeVersion(params["resumeContractVersion"]);
    if (this.resumeSessionLog !== null && this.resumeContractVersion === null) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const remainingMs = safeInt(params["remainingMs"], 1, MAX_REMAINING_MS);
    this.io.tighten(remainingMs);
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    this.phase = "SOLVING";
    this.solveStarted = true;
    this.runSolve(id, problem).catch(() => {
      this.io.fail(new Error(ERROR_CODES.FIELD_VALUE));
    });
  }

  private async runSolve(id: string, problem: string): Promise<void> {
    const sessionId = this.sessionId;
    const options = this.options;
    if (sessionId === null || options === null) {
      this.io.fail(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    if (options.domain === "embodied") {
      return this.runEmbodiedSolve(id, problem);
    }
    const budget = this.io.remainingMs();
    const origin = performance.now();
    const now = (): number => origin + Math.max(0, budget - this.io.remainingMs());
    const ports: AgentPorts = {
      model: { generate: (request: AgentModelRequest) => this.callModel(request) },
      effect: this.effectAvailable
        ? { execute: (request: P3EffectRequest) => this.callEffect(request) }
        : null,
      catalog: this.methodAvailable ? { read: (remainingMs: number) => this.callCatalog(remainingMs) } : null,
      asset: { call: (request: AgentAssetRequest) => this.callAsset(request) },
      mathAsset: { execute: (request: MathAssetPortRequest) => this.callMathAsset(request) },
    };
    let result: Awaited<ReturnType<typeof runAgentLoop>>;
    try {
      result = await runAgentLoop(problem, sessionId, {
        maxModelCalls: options.maxModelCalls,
        maxWorkUnits: options.maxWorkUnits,
        maxEffects: options.maxEffects,
        maxReviews: options.maxReviews,
        maxMethodLoads: options.maxMethodLoads,
        maxRepairs: options.maxRepairs,
        maxConsensus: options.maxConsensus,
        maxR0: options.maxR0,
        remainingMs: budget,
        policy: options.policy,
        deriveBudget: options.deriveBudget,
        now,
        ...(this.resumeSessionLog === null
          ? {}
          : {
              resumeSessionLog: this.resumeSessionLog,
              resumeContractVersion: this.resumeContractVersion,
            }),
        // Absent unless the Host advertised `AVAILABLE_BOUNDED`, so every
        // default run keeps the exact same option object.
        ...(this.exploreAvailable ? { allowExploration: true } : {}),
      }, ports);
    } catch (error) {
      this.io.fail(error);
      return;
    }
    if (this.pending !== null) {
      this.io.fail(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    const summary = result.summary;
    const candidateRequestId =
      summary.status === "candidate"
        ? result.privateState.decision.protectedCandidate?.sourceRequestId ?? null
        : null;
    this.phase = "DONE";
    // Defect 3: hand the immutable SessionLog back to the Host so a checkpoint
    // can export the real event sequence instead of an empty prefix. The bulky
    // model-visible `messages` are replaced by their recorded context hash so the
    // frame stays within the fixed IPC frame bound while every event identity
    // (seq/kind/hash/size) is preserved.
    const sessionLog = (result.privateState.sessionLog?.events ?? []).map((event) => {
      if (event.kind === "MODEL_REQUEST") {
        const { phase, requestId, contextHash, contextBytes } = event.data as {
          phase?: unknown;
          requestId?: unknown;
          contextHash?: unknown;
          contextBytes?: unknown;
        };
        return { seq: event.seq, kind: event.kind, data: { phase, requestId, contextHash, contextBytes, __chain: (event.data as Record<string, unknown>)["__chain"] } };
      }
      return { seq: event.seq, kind: event.kind, data: event.data };
    });
    this.io.send(
      {
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: this.manifest.protocolVersion,
          sessionId,
          summary: p2Snapshot(summary, true),
          candidateRequestId,
          trace: p2Snapshot(result.privateState.session.events, true),
          sessionLog: p2Snapshot(sessionLog, true),
        },
      },
      "session.solve",
    );
  }

  private handleStop(id: string, params: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "session.stop", "params", params, this.sessionId ?? undefined);
    if (this.stopSent) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    // Reaching this point means the phase gate already accepted the stop, so a
    // stop while `session.solve` is still in flight can never end the process
    // silently: it is rejected as ILLEGAL_TRANSITION by `onRequest` and no
    // `stopped: true` is ever written for it.
    this.stopSent = true;
    this.phase = "STOP";
    this.io.stop({
      jsonrpc: "2.0",
      id,
      result: {
        protocolVersion: this.manifest.protocolVersion,
        sessionId: this.sessionId,
        stopped: true,
      },
    });
  }

  private callAsset(request: AgentAssetRequest): Promise<AgentAssetDescriptor> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const id = `node-asset-${request.assetId}`;
    return new Promise<AgentAssetDescriptor>((resolve, reject) => {
      this.pending = { id, method: "asset.scoped", resolve: resolve as (value: unknown) => void, reject };
      try {
        this.io.send(
          {
            jsonrpc: "2.0",
            id,
            method: "asset.scoped",
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              assetGroup: request.group,
              assetId: request.assetId,
              scopeId: request.scopeId,
              contractVersion: request.contractVersion,
            },
          },
          "asset.scoped",
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private settleAsset(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "asset.scoped", "result", result, this.sessionId ?? undefined);
    const descriptor = result["descriptor"];
    if (!isPlainObject(descriptor)) {
      this.pending = null;
      pending.reject(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    this.pending = null;
    pending.resolve(p2Snapshot(descriptor));
  }

  private callMathAsset(request: MathAssetPortRequest): Promise<MathAssetResult> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.options !== null && this.effectCalls >= this.options.maxEffects) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const id = `node-math-asset-${this.mathAssetCalls + 1}`;
    this.mathAssetCalls += 1;
    this.effectCalls += 1;
    return new Promise<MathAssetResult>((resolve, reject) => {
      this.pending = {
        id,
        method: "math_asset.execute",
        resolve: resolve as (value: unknown) => void,
        reject,
      };
      try {
        this.io.send(
          {
            jsonrpc: "2.0",
            id,
            method: "math_asset.execute",
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              request: {
                action: "math_asset",
                assetId: request.assetId,
                ...(request.target ? { target: request.target } : {}),
                input: request.input,
                binding: request.binding,
              },
            },
          },
          "math_asset.execute",
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private embodiedCalls = 0;
  private embodiedModelCalls = 0;

  private callEmbodied(method: string, params: Record<string, unknown>): Promise<unknown> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const id = `node-embodied-${this.embodiedCalls + 1}`;
    this.embodiedCalls += 1;
    const cleanParams: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined) cleanParams[k] = v;
    }
    return new Promise((resolve, reject) => {
      this.pending = { id, method: method as Pending["method"], resolve: resolve as (value: unknown) => void, reject };
      try {
        this.io.send(
          {
            jsonrpc: "2.0", id, method,
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              ...cleanParams,
            },
          },
          method as AgentHostMethod | AgentHostV14Method,
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private settleEmbodied(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, pending.method, "result", result, this.sessionId ?? undefined);
    this.pending = null;
    const remainingMs = safeInt(result["remainingMs"], 0, MAX_REMAINING_MS);
    this.io.tighten(remainingMs);
    pending.resolve(result["result"]);
  }

  private settleMathAsset(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "math_asset.execute", "result", result, this.sessionId ?? undefined);
    const mathResult = result["result"];
    if (!isPlainObject(mathResult)) {
      this.pending = null;
      pending.reject(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    if (mathResult["catalogDigest"] !== MATH_ASSET_CATALOG_DIGEST) {
      this.pending = null;
      pending.reject(new Error(ERROR_CODES.FIELD_VALUE));
      return;
    }
    const remainingMs = safeInt(result["remainingMs"], 0, MAX_REMAINING_MS);
    this.pending = null;
    this.io.tighten(remainingMs);
    const receipts = Array.isArray(result["receipts"]) ? result["receipts"] : undefined;
    const resolved = receipts ? { ...mathResult, receipts } : mathResult;
    pending.resolve(p2Snapshot(resolved, true) as unknown as MathAssetResult);
  }

  private callModel(request: AgentModelRequest): Promise<AgentModelReceipt> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const id = `node-${request.requestId}`;
    const remainingMs = Math.min(request.remainingMs, this.io.remainingMs());
    if (remainingMs <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    this.modelStarted = true;
    return new Promise<AgentModelReceipt>((resolve, reject) => {
      this.pending = { id, method: "model.generate", resolve: resolve as (value: unknown) => void, reject, requestId: request.requestId };
      try {
        this.io.send(
          {
            jsonrpc: "2.0",
            id,
            method: "model.generate",
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              request: p2Snapshot({ ...request, remainingMs }),
            },
          },
          "model.generate",
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private callEffect(request: P3EffectRequest): Promise<P3EffectReceipt> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const isMethod = request.action.action === "method";
    const id = `node-${request.effectId}`;
    const method = isMethod ? "method.load" : "tool.execute";
    const remainingMs = Math.min(request.remainingMs, this.io.remainingMs());
    if (remainingMs <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const sent = p2Snapshot({ ...request, remainingMs }) as P3EffectRequest;
    return new Promise<P3EffectReceipt>((resolve, reject) => {
      this.pending = {
        id,
        method,
        resolve: resolve as (value: unknown) => void,
        reject,
        effectRequest: sent,
      };
      try {
        this.io.send(
          {
            jsonrpc: "2.0",
            id,
            method,
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              request: sent,
            },
          },
          method,
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private callCatalog(remainingMs: number): Promise<P2MethodCatalog> {
    if (this.pending !== null) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (!this.methodAvailable || this.catalogRead || this.modelStarted || this.phase !== "SOLVING") {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    if (this.io.remainingMs() <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    const window = Math.min(remainingMs, this.io.remainingMs());
    if (window <= MIN_REMAINING_MS) {
      return Promise.reject(new Error(ERROR_CODES.FIELD_VALUE));
    }
    this.catalogRead = true;
    return new Promise<P2MethodCatalog>((resolve, reject) => {
      this.pending = {
        id: CATALOG_FRAME_ID,
        method: "method.catalog",
        resolve: resolve as (value: unknown) => void,
        reject,
      };
      try {
        this.io.send(
          {
            jsonrpc: "2.0",
            id: CATALOG_FRAME_ID,
            method: "method.catalog",
            params: {
              protocolVersion: this.manifest.protocolVersion,
              sessionId: this.sessionId,
              remainingMs: window,
            },
          },
          "method.catalog",
        );
      } catch (error) {
        this.pending = null;
        reject(error);
      }
    });
  }

  private settleModel(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "model.generate", "result", result, this.sessionId ?? undefined);
    if (result["requestId"] !== pending.requestId) {
      fail(ERROR_CODES.ID_MISMATCH);
    }
    const receipt = result["receipt"];
    if (!isPlainObject(receipt)) {
      fail(ERROR_CODES.FIELD_TYPE);
    }
    const transportStatus = receipt["transportStatus"];
    if (
      transportStatus !== "COMPLETE" &&
      transportStatus !== "TRUNCATED" &&
      transportStatus !== "ERROR" &&
      transportStatus !== "UNKNOWN"
    ) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const text = receipt["text"];
    if (typeof text !== "string" || [...text].length > 20000) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const remainingMs = safeInt(receipt["remainingMs"], 0, MAX_REMAINING_MS);
    this.pending = null;
    this.io.tighten(remainingMs);
    pending.resolve(
      p2Snapshot({ transportStatus, text, remainingMs }) as AgentModelReceipt,
    );
  }

  private settleEffect(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, pending.method, "result", result, this.sessionId ?? undefined);
    const receipt = result["receipt"];
    if (!isPlainObject(receipt)) {
      fail(ERROR_CODES.FIELD_TYPE);
    }
    const effectRequest = pending.effectRequest;
    if (effectRequest === undefined) {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    let checked: P3EffectReceipt;
    try {
      checked = p3EffectReceipt(receipt, effectRequest);
    } catch {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const remainingMs = safeInt(result["remainingMs"], 0, MAX_REMAINING_MS);
    this.pending = null;
    this.io.tighten(remainingMs);
    pending.resolve(checked);
  }

  private settleCatalog(pending: Pending, result: Record<string, unknown>): void {
    agentHostPayload(this.manifest, "method.catalog", "result", result, this.sessionId ?? undefined);
    const catalog = result["catalog"];
    let checked: P2MethodCatalog;
    try {
      checked = p3MethodCatalog(catalog);
    } catch {
      fail(ERROR_CODES.FIELD_VALUE);
    }
    const remainingMs = safeInt(result["remainingMs"], 0, MAX_REMAINING_MS);
    this.pending = null;
    this.io.tighten(remainingMs);
    pending.resolve(checked);
  }
}
