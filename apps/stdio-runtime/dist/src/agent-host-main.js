/**
 * @astra/stdio-runtime — unified AgentLoop local Host entry point.
 *
 * Loads the single Agent Host manifest, binds the existing single-reader
 * `P2HostChannel` to an Agent Host codec and forwards every frame to
 * `AgentHostFlow`. No second reader, framing or JSON parser is introduced
 * here, and this module never auto-executes: `main.ts` selects it explicitly
 * for the `--agent-loop` profile.
 */
import { existsSync, readFileSync } from "node:fs";
import { agentHostPayload, parseAgentHostFrame, validateAgentHostV14Manifest, } from "@astra/protocol";
import { P2HostChannel } from "./p2-host-channel.js";
import { AgentHostFlow } from "./agent-host-flow.js";
/**
 * The manifest URL. A self-contained precompiled bundle ships the schema next
 * to it (`./schema/...`); a normal in-repo build falls back to the workspace
 * package export. This keeps the bundle runnable without node_modules.
 */
function manifestUrl() {
    // v1.5 embodied domain opt-in via ASTRA_DOMAIN=embodied; default stays v1.4.
    // A missing selected schema must fail closed (no silent sibling fallback).
    const domain = (typeof process !== "undefined" && process.env?.ASTRA_DOMAIN) || "math";
    const schemaName = domain === "embodied"
        ? "agent-host-v15-embodied.schema.json"
        : "agent-host-v14.schema.json";
    const sibling = new URL(`./schema/${schemaName}`, import.meta.url);
    if (existsSync(sibling)) {
        return sibling;
    }
    return new URL(import.meta.resolve(`@astra/protocol/schema/${schemaName}`));
}
function loadManifest() {
    const raw = JSON.parse(readFileSync(manifestUrl(), "utf8"));
    const version = raw["protocolVersion"];
    if (version === "1.5-embodied-agentarts") {
        // v1.5 embodied manifest shares the v1.4 envelope/limits and adds embodied
        // methods; Python's load_v15_manifest performs the strict method validation.
        return raw;
    }
    if (version !== "1.4-unified-math-assets") {
        throw new Error("VERSION_MISMATCH");
    }
    return validateAgentHostV14Manifest(raw);
}
let started = false;
export function startAgentHost(startedAt = performance.now()) {
    if (started) {
        return;
    }
    started = true;
    let manifest;
    try {
        manifest = loadManifest();
    }
    catch (error) {
        const code = error instanceof Error && error.message === "VERSION_MISMATCH"
            ? "VERSION_MISMATCH"
            : "MANIFEST_INVALID";
        process.stderr.write(`${code}\n`);
        process.exitCode = 1;
        return;
    }
    const codec = {
        parse: (bytes) => parseAgentHostFrame(bytes, manifest),
        payload: (method, side, value) => agentHostPayload(manifest, method, side, value),
    };
    const channel = new P2HostChannel(manifest, startedAt, codec);
    const flow = new AgentHostFlow(manifest, {
        remainingMs: () => channel.remainingMs(),
        tighten: (ms) => channel.tighten(ms),
        send: (message, method) => channel.send(message, method),
        stop: (message) => channel.stop(message),
        fail: (error) => channel.fail(error),
    });
    channel.start((message) => flow.handle(message));
}
// Auto-start when executed directly as script or with --agent-loop
const scriptArg = process.argv[1] ? process.argv[1].replace(/\\/g, "/") : "";
if (scriptArg.endsWith("agent-host-main.js") ||
    scriptArg.endsWith("agent-host-main.ts") ||
    scriptArg.endsWith("stdio-runtime.bundle.mjs") ||
    process.argv.includes("--agent-loop")) {
    startAgentHost();
}
