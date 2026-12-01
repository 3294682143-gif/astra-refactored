/**
 * DomainPlugin — the four-hook seam between the TS agent loop and a domain.
 *
 * Thin-adapter strategy (blueprint): the math domain keeps its original code
 * path in agent-loop.ts untouched; only the embodied domain is dispatched
 * through this interface.  All hooks are pure functions (no I/O, no network),
 * so every plugin decision is offline-testable and replay-safe.
 */

export interface DomainR0RolePrompt {
  readonly role: string;
  readonly dimension: string;
  readonly prompt: string;
}

export interface DomainClosureDefect {
  readonly kind: string;
  readonly detail: string;
  readonly obligationId?: string | undefined;
}

export interface DomainRouteAdvice {
  readonly methodIds: readonly string[];
  readonly toolNames: readonly string[];
  readonly ragTags: readonly string[];
  readonly rsiSkill: string | null;
}

export interface DomainSelfCert {
  readonly accepted: boolean;
  readonly reason: string;
}

export interface DomainRepairVerdict {
  readonly admitted: boolean;
  readonly reason: string;
}

export interface DomainPlugin {
  readonly domainId: "math" | "embodied";
  /** M1: compile the task into a domain contract view (obligations/DAG). */
  compileContract(problem: string, contextMeta?: Record<string, unknown>): unknown;
  /** R0: isolated role prompts for the independent safety review panel. */
  buildR0RolePrompts(contract: unknown): Record<string, DomainR0RolePrompt>;
  /** Knowledge/tool routing: RAG tags, MCP tools, RSI skill preference. */
  routeKnowledgeAndTools(
    contract: unknown,
    catalog: readonly unknown[],
    observations: readonly unknown[],
  ): DomainRouteAdvice;
  canonicalCandidateKey(proposal: string): string;
  /** Model self-assessment is never physical verification (R-4). */
  extractSelfCertificate(packet: unknown): DomainSelfCert;
  evaluateClosureDefects(
    contract: unknown,
    packet: unknown,
    observations: readonly unknown[],
  ): readonly DomainClosureDefect[];
  /** REPAIR must bind a physical witness and change >= 1 physical variable. */
  validateMonotonicRepair(
    parentDefects: readonly DomainClosureDefect[],
    childDefects: readonly DomainClosureDefect[],
    actionDiff: unknown,
  ): DomainRepairVerdict;
}
