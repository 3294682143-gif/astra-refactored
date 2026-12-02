/**
 * Domain router for the unified AgentLoop (v1.5-embodied-agentarts).
 *
 * The math runAgentLoop is used unchanged (zero math regression); only the
 * embodied domain is dispatched to the DomainPlugin-governed embodied loop.
 * Domain-specific keys are stripped before delegating so the math option
 * whitelist stays untouched.
 */
import { runAgentLoop } from "./agent-loop.js";
import {
  runEmbodiedAgentLoop,
  type EmbodiedLoopOptions,
  type EmbodiedPorts,
  type EmbodiedRunResult,
} from "./embodied-loop.js";
import type {
  AgentLoopOptions,
  AgentLoopResult,
  AgentPorts,
  EmbodiedBudgetPolicy,
} from "@astra/protocol";

export interface DomainRoutedOptions extends AgentLoopOptions {
  readonly embodiedBudget?: Partial<EmbodiedBudgetPolicy>;
  readonly distillOnSuccess?: boolean;
}

export async function runAgentLoopWithDomain(
  problem: string,
  sessionId: string,
  options: DomainRoutedOptions,
  ports: AgentPorts | EmbodiedPorts,
): Promise<AgentLoopResult | EmbodiedRunResult> {
  if (options.domain === "embodied") {
    const loopOptions: EmbodiedLoopOptions = {
      budget: options.embodiedBudget ?? {},
      distillOnSuccess: options.distillOnSuccess ?? false,
    };
    return runEmbodiedAgentLoop(problem, sessionId, loopOptions, ports as EmbodiedPorts);
  }
  const { domain: _domain, embodiedBudget: _budget, distillOnSuccess: _distill, ...mathOptions } = options;
  return runAgentLoop(problem, sessionId, mathOptions as AgentLoopOptions, ports as AgentPorts);
}
