# Astra refactor work copy

This is a separate source-only work copy of General Full RC2. Frozen baselines, historical evaluations and the model mailbox are outside this repository and must not be modified.

The supervising assistant owns scope and acceptance. Implementation patches are authored by the explicitly assigned dsh `mass/deepseek-v4.1-flash` executor, reviewed and applied by the supervisor. Do not claim model-authored tests were run until the supervisor records actual results.

Keep the official `user_agent.ReasoningAgent(client=...).solve(problem, metadata)` interface. All submitted model access goes through the injected public client. Provider endpoints may be recorded in configuration. API keys/credentials must come from the environment or a secrets store and must never be committed. Standard answers, targeted question cards or hidden-test data do not belong here.

Preserve request admission, original deadlines, unknown-request responsibility and bounded tool execution. Never evaluate arbitrary model Python on the host. Never equate tool completion, protocol completion or model self-assessment with mathematical verification.

Use apply_patch for source edits. Do not commit personal installation profiles, local logs, evaluator state or model mailbox files. Optional WASI assets must be separately provisioned and accepted at the actual installation path; absence must not trigger host-Python fallback.

Run focused offline tests for each slice. Live mathematical evaluation, installing dependencies, publishing and pushing require their own explicit scope; no repository or account defaults may be changed as a side effect.

## Change logging (mandatory)

Every modification to this repository must be accompanied by a corresponding log entry before it is considered complete. Append a dated note to the project work log (`融合工作日志.md`), and for focused remediations also to the relevant operations log (e.g. `审查整改操作日志.md`). Each entry must record:

- what was changed and why (linked to the requirement, review item or experiment),
- the verification actually run — commands, exit codes and test counts, never inferred or aspirational results,
- any remaining unclosed items or environment limitations.

Changes to `AGENTS.md` itself are no exception: they must also be logged. A commit that lacks its corresponding log update is considered incomplete.

### Log pushing (pre-authorized by the user)

Log-class documents are pre-authorized for direct push after every change. After a modification that updates `融合工作日志.md`, `审查整改操作日志.md` (or any other operations/experiment log), or `AGENTS.md` itself, the assistant MUST:

1. commit the change locally with the log update included in the same commit, and
2. push the commit to the remote immediately, without asking for confirmation again.

This pre-authorization applies only to log-class files (and `AGENTS.md`). Any push that includes non-log source code, configuration, datasets, or other artifacts still requires the user's explicit confirmation each time, even when log files ride along in the same commit — in that case, split into two commits (logs + others) so the logs can be pushed directly while the rest awaits approval.

