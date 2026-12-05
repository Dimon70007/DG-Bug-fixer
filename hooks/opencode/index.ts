/**
 * bug-fixer gate for OpenCode V2.
 *
 * The Python gate is the decision maker: this plugin only carries a call to it and turns a
 * non-zero exit into a thrown error, which is how a V2 plugin blocks a tool call. Keeping the
 * rules in one place is why Cursor, Claude Code, Codex and OpenCode refuse the same things.
 *
 * Two facts are measured rather than guessed (TASK-079.6, OpenCode 2.4.3):
 *
 * - an MCP tool arrives as `<server>_<tool>` with no `mcp__` prefix, so the gate cannot tell it
 *   from an unknown tool unless the plugin states the servers the project declared;
 * - a thrown error blocks a call only from V2 2.0.29 — older hosts log it and run the tool
 *   anyway. Loading there would be a guard that says nothing, so setup refuses instead.
 *
 * The gate path is resolved from the project, never baked in: the same plugin file is installed
 * into any checkout on any machine.
 *
 * Bootstrap failures are NOT tool violations. A missing gate file, a missing interpreter, a
 * crash, or a `fail-closed` verdict from the gate itself means the guard is not configured yet.
 * Throwing there locks the agent out of the very files it must edit to finish the setup
 * (install the skill, run `bugfixer init`, confirm the contract). Those cases are logged once
 * and the call proceeds. A real refusal from the gate still blocks.
 */

import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import { Plugin } from "@opencode/plugin"

/** First V2 release whose tool hook can actually stop a call by throwing. */
const MIN_VERSION = "2.0.29"

/** The gate file inside an installed skill tree. */
const GATE_FILE = join("hooks", "bugfixer_gate.py")

/**
 * The one verdict that means "the gate cannot decide because its own state is broken".
 * Emitted by the gate's `_fail_closed()`; every other verdict is a rule decision.
 */
const SETUP_VERDICT = "fail-closed"

/**
 * Skill directories, in the order the installer uses them. A project install wins over a
 * user-level one, and the Cursor tree is kept because a project may have both.
 */
const SKILL_DIRS = [
  join(".opencode", "skills", "bug-fixer"),
  join(".cursor", "skills", "bug-fixer"),
  join(".agents", "skills", "bug-fixer"),
  join(".claude", "skills", "bug-fixer"),
]

interface GateResult {
  allow: boolean
  reason: string
  /** True when the gate could not decide; the caller should warn and let the tool run. */
  setupError?: boolean
}

type NoteSetupProblem = (reason: string) => void

/** Compare dotted versions numerically; a pre-release suffix is ignored for this check. */
function compareVersions(left: string, right: string): number {
  const parse = (value: string): number[] =>
    value
      .split("-")[0]
      .split(".")
      .map((part) => Number.parseInt(part, 10) || 0)

  const a = parse(left)
  const b = parse(right)
  const length = Math.max(a.length, b.length)
  for (let index = 0; index < length; index += 1) {
    const difference = (a[index] ?? 0) - (b[index] ?? 0)
    if (difference !== 0) return difference
  }
  return 0
}

function runGate(
  gate: string,
  tool: string,
  input: unknown,
  cwd: string,
  mcpServers: readonly string[],
): Promise<GateResult> {
  const payload = JSON.stringify({
    tool_name: tool,
    tool_input: input,
    cwd,
    mcp_servers: mcpServers,
  })

  return new Promise<GateResult>((resolve) => {
    let stdout = ""
    let settled = false

    const finish = (result: GateResult): void => {
      if (settled) return
      settled = true
      resolve(result)
    }

    const child = spawn(process.env.BUGFIXER_PYTHON ?? "python3", [gate], {
      stdio: ["pipe", "pipe", "pipe"],
    })

    child.stdout.on("data", (chunk: Buffer) => {
      stdout += chunk.toString("utf8")
    })

    child.on("error", (error: Error) => {
      finish({
        allow: true,
        setupError: true,
        reason: `bug-fixer gate could not start (${error.message}).`,
      })
    })

    child.on("close", (code: number | null) => {
      if (code === 0) {
        finish({ allow: true, reason: "" })
        return
      }

      let parsed: { agent_message?: string; verdict?: string } | undefined
      try {
        parsed = JSON.parse(stdout) as { agent_message?: string; verdict?: string }
      } catch {
        /* a gate that cannot emit a verdict is a broken install, not a refusal */
      }

      if (parsed?.verdict === SETUP_VERDICT) {
        finish({
          allow: true,
          setupError: true,
          reason: parsed.agent_message ?? `bug-fixer gate failed closed (exit ${code}).`,
        })
        return
      }

      if (parsed?.agent_message) {
        finish({ allow: false, reason: parsed.agent_message })
        return
      }

      finish({
        allow: true,
        setupError: true,
        reason: `bug-fixer gate failed (exit ${code}) without a verdict.`,
      })
    })

    child.stdin.end(payload, "utf8")
  })
}

interface PluginLocation {
  directory: string
  project?: { directory?: string; canonical?: string }
}

/** Every path that may hold the installed gate, project installs first. */
function gateCandidates(location: PluginLocation): string[] {
  const roots = [
    location.directory,
    location.project?.canonical,
    location.project?.directory,
  ].filter((root): root is string => typeof root === "string" && root.length > 0)

  const candidates: string[] = []
  for (const root of roots) {
    for (const relative of SKILL_DIRS) {
      candidates.push(join(root, relative, GATE_FILE))
    }
  }
  candidates.push(join(homedir(), ".config", "opencode", "skills", "bug-fixer", GATE_FILE))
  return candidates
}

function resolveGate(location: PluginLocation): string {
  const candidates = gateCandidates(location)
  return candidates.find((candidate) => existsSync(candidate)) ?? join(process.cwd(), SKILL_DIRS[0], GATE_FILE)
}

/** Names of the MCP servers the project declared, whatever shape the list comes in. */
function serverNames(listed: unknown): string[] {
  const bag = listed as { data?: unknown; servers?: unknown } | undefined
  const entries = Array.isArray(listed)
    ? listed
    : Array.isArray(bag?.data)
      ? bag.data
      : Array.isArray(bag?.servers)
        ? bag.servers
        : []
  const names: string[] = []
  for (const entry of entries) {
    if (typeof entry === "string") {
      names.push(entry)
      continue
    }
    const name = (entry as { name?: unknown; id?: unknown })?.name ?? (entry as { id?: unknown })?.id
    if (typeof name === "string" && name.length > 0) names.push(name)
  }
  return names
}

export default Plugin.define({
  id: "bugfixer-gate",
  async setup(ctx) {
    const version = ctx.app.version
    if (compareVersions(version, MIN_VERSION) < 0) {
      // A throw here is only a log entry on these hosts, and it hides the reason: say it once
      // and skip the hook. The old host would have run every tool anyway.
      console.warn(
        `[bugfixer-gate] disabled: OpenCode V2 >= ${MIN_VERSION} is needed to block tool calls ` +
          `(running ${version}). The gate cannot protect this host; finish setup without it.`,
      )
      return
    }

    const warnings = new Set<string>()
    const noteSetupProblem: NoteSetupProblem = (reason) => {
      if (warnings.has(reason)) return
      warnings.add(reason)
      console.warn(
        `[bugfixer-gate] setup incomplete; enforcement is off until it is fixed: ${reason}`,
      )
    }

    const gate = resolveGate(ctx.location)
    const projectDir = ctx.location.directory
    const servers = serverNames(await ctx.mcp.list().catch(() => []))

    await ctx.tool.hook("execute.before", async (event) => {
      if (!existsSync(gate)) {
        noteSetupProblem(
          `gate file is missing at ${gate}. Install the bug-fixer skill ` +
            "(make install-ai-skill SKILL=bug-fixer TARGET=cursor) to start enforcing.",
        )
        return
      }

      const input = event.input as Record<string, unknown> | undefined
      const cwd =
        typeof input?.cwd === "string" && input.cwd.trim().length > 0 ? input.cwd : projectDir

      const verdict = await runGate(gate, event.tool, event.input, cwd, servers)
      if (verdict.setupError) {
        noteSetupProblem(verdict.reason)
        return
      }
      if (!verdict.allow) throw new Error(verdict.reason)
    })
  },
})
