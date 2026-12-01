/**
 * MathDomainPlugin — interface-completeness wrapper over the existing math
 * functions.  The production math path in agent-loop.ts is NOT routed through
 * this plugin (only the embodied domain is dispatched), which is what keeps
 * the math engine at zero regression by construction.  These delegates exist
 * so a future unified loop can treat both domains symmetrically.
 */
import { compileP2Contract } from "@astra/math-contract";
import { answerClosureDefects, type AnswerClosureInput } from "../agent-answer-closure.js";
import type {
  DomainClosureDefect,
  DomainPlugin,
  DomainR0RolePrompt,
  DomainRepairVerdict,
  DomainRouteAdvice,
  DomainSelfCert,
} from "./domain-plugin.js";

export const MathDomainPlugin: DomainPlugin = {
  domainId: "math",
  compileContract: (problem: string, contextMeta?: Record<string, unknown>) =>
    compileP2Contract(problem, String(contextMeta?.sessionId ?? "math-domain")),
  // The original MEANING/METHOD/TASK_TOOL prompts stay inside P4R0ReviewSession.
  buildR0RolePrompts: (): Record<string, DomainR0RolePrompt> => ({}),
  // The production math routing stays on semanticMathAssetRoute & friends.
  routeKnowledgeAndTools: (): DomainRouteAdvice => Object.freeze({
    methodIds: [] as readonly string[],
    toolNames: [] as readonly string[],
    ragTags: [] as readonly string[],
    rsiSkill: null,
  }),
  canonicalCandidateKey: (proposal: string) => proposal.trim().replace(/\s+/gu, " "),
  extractSelfCertificate: (): DomainSelfCert => Object.freeze({
    accepted: false,
    reason: "model self-assessment is not mathematical verification",
  }),
  evaluateClosureDefects: (_contract: unknown, packet: unknown): readonly DomainClosureDefect[] =>
    answerClosureDefects(packet as AnswerClosureInput) as unknown as readonly DomainClosureDefect[],
  // The bounded math repair loop keeps its original in-loop validation.
  validateMonotonicRepair: (): DomainRepairVerdict => Object.freeze({
    admitted: true,
    reason: "math domain keeps its original in-loop repair validation",
  }),
};
