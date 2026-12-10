# dg-bug-fixer

A five-phase debugging skill for coding agents. It stops the agent from writing a fix before
the cause is known, and it makes every fix a probe of a **named** hypothesis.

```
Phase 0 (setup, outside the automaton: project contract + ## Clarifications)

Phase 1 (baseline) --REPRODUCED--> Phase 2 (route)
                                      |         |
                        ALREADY_TRIED |         | FIRST_GUESS
                                      v         v
                            Phase 3 (research) --HYPOTHESIS_READY--> Phase 4 (probe)
                                      ^                                   |
                                      |                                   | PROVEN
                    QUEUE_EXHAUSTED / DEEPEN_SAME                         v
                                      |                            Phase 5 (decide)
                                      +-----------------------------------+

Phase 4 is a loop: NEXT_IN_QUEUE (4->4) takes the next hypothesis by Rank.
Terminals by status, not by edge: BLOCKED, LIMIT_REACHED (A = 10), DONE, PARTIAL.
```

- **Phase 0** reads or writes the contract, then **creates the task file** with `bugfixer new`
  (below). Clarification comes before any work: 3–7 `Q:`/`A:` pairs, or a named
  `Clarification gap:`, or explicit `Assumption:` lines in a headless run.
- **Phase 1** builds a failing test, an e2e test, and a full-suite baseline. No production
  code changes are allowed yet, and the task must be clarified first: 3–7 `Q:`/`A:` pairs, or
  a named `Clarification gap:`, or explicit `Assumption:` lines in a headless run.
- **Phase 2** routes. If an `Attempt <k> consumed` line already exists and nothing is
  confirmed, it goes to research; otherwise it writes exactly one obvious hypothesis `H0` and
  goes straight to the probe phase. It does not edit code.
- **Phase 3** researches: collects logs, searches by the exact lines it found, and writes each
  candidate as `### H<n>`. A `Merge:` line records whether any predictions coincided.
- **Phase 4** probes one hypothesis at a time, by `Rank`. RED on the target tests, then the code
  change (`Attempt`), then GREEN on the full suite. Each iteration writes its own
  `### F<n>` block and ends in a verdict.
- **Phase 5** runs only after `CONFIRMED`. Four conditions must hold at once: the RED test
  passes, the e2e test passes, no baseline-green test turned red, and debug logging is gone.
  Then it picks `DONE`, `PARTIAL` (with `## Remaining`), or `BLOCKED` (with `Причина` and
  `Логи`).

**Eight named edges, and two of them lead `4→3`.** `QUEUE_EXHAUSTED` (refuted, nothing left to
probe → research again) and `DEEPEN_SAME` (partially right → deepen the same hypothesis) are
different verdicts with different proofs. They are why the transition table is keyed by edge
name rather than by phase pair: a pair-keyed dict holds one of them and silently loses the
other.

Two counters, both derived from the ledger:

| Counter | Counts | Limit |
|---|---|---|
| `A` | probes that reached a code change (`Attempt <k> consumed`) | **10** |
| `R<h>` | re-runs of one hypothesis's target tests (`Recheck H<n> #<k>`) | **5** |

`Recheck` does **not** consume `A`: repairing a broken test is repairing the instrument, not
new work. `A` can be reset only by the operator, on a `Counter reset: A -> 0 (by operator: …)`
line.

Findings go into the **target task file** as `H<n>` and `F<n>` blocks. This skill does not
create a `DEBUG.md`; one ledger, not two.

### It is project-agnostic, and it adapts before it works

The five phases are the same everywhere. The commands are not: a Rust crate runs
`cargo test`, a Python service runs `make test`, and some projects have no web access at
all. So before Phase 1 the skill reads a **project contract** and takes four values from it:

- where findings go,
- the full-suite test command (the gate),
- which search tools are allowed, if any,
- extra prohibitions for that project.

Lookup order: `bug-fixer.project.md` in the project root, then a path you name, then the
skill **asks** and writes the file using the template. It does not guess a test command.
See [`references/project-contract.md`](references/project-contract.md) for the template and
two filled examples.

**The task file is created, not improvised.** `bugfixer new` writes the four parts a run keeps —
the description, the phase-1 results, the subtask list and the report — plus one file per `--subtask`
and the table rows that name them:

```bash
bugfixer new <ledger> --title "..." --description "..." --subtask "..." --subtask "..."
```

`<ledger>` must match the contract's `Task/bug file:` pattern; the plugin does not choose it. An
existing file is never replaced: a ledger is a run's history. Omit every `--subtask` for a task you
have not divided yet — the gate reads an empty table as one text.

Mirroring also repairs older task tables with numeric IDs such as `096.1`: every declared row becomes
a stable `ST-<n>-<slug>.md` beside `main.md`, and its status marker is retained in the mirrored table.
The original task file remains unchanged.

**Subtask decomposition is flat, never nested.** A new subtask is a **sibling row** in the parent
task's subtask table and a **sibling file beside the other subtask files**:

```markdown
| ST-3 | parent work | [ST-3-parent-work.md](ST-3-parent-work.md) | ⚠️ partial |
| ST-7 | clarify layout (for ST-3) | [ST-7-clarify-layout.md](ST-7-clarify-layout.md) | ⬜ open |
```

`(for ST-<k>)` is only a parent label on the sibling row. `ST-<k>/ST-<m>.md` and equivalent nested
layouts are invalid and unreadable; the reader does not descend into them.

**How many subtasks is your decision, not a default.** Every economics number of the split depends on
it: measured on a ledger `bugfixer new` produced, **one subtask costs about 3% more per open** than the
same work in one file, and **eight subtasks read about two thirds less**. A run told to split with no
number in mind gets the cost without the saving.

Validate the result with the installed skill's `bin/bugfixer doctor` entry point: it reads the file
by the same rules the gate does, so a contract it accepts is one the gate can actually enforce.
The installer does not add a global `bugfixer` command or edit shell startup files. Two fields
deserve a word, because both used to be wrong:

- **`Test paths:`** is required, and it is *not* a fifth requirement. It is a detail of the
  full-suite point: `§1` forbids production edits before the cause is confirmed while
  allowing test edits, so the gate must be able to tell them apart, and `§0` forbids
  guessing a path. The contract therefore carries it inside point 2.
- **`Raw dumps:`** is optional. Without it, logs too large for the task file stay in the
  task file (`§5.3`); `doctor` warns and exits `0`.

Before stage 2 the template omitted `Test paths:` altogether, so a project that followed the
template produced a gate that could not find its own ledger and silently allowed every write.

---

## What is in here

```
bug-fixer/
├── SKILL.md                      # the skill: phases, edges, counters, prohibitions
├── .cursor-plugin/
│   └── plugin.json               # Cursor plugin manifest (skill root = the skill)
├── LICENSE                       # MIT
├── install.py                    # installer (not copied into targets)
├── install.sh                    # argv forwarder for install.py
├── references/
│   ├── workflow.md               # discriminators, results tables, anti-patterns
│   ├── init.md                   # step 0a: confirm what `init` derived
│   ├── project-rule.md           # the rules file: why the main channel is not a hook
│   ├── project-contract.md       # TEMPLATE: fill this for your project
│   └── invariant-matrix.json     # spec §13: which test holds each invariant, both ways
├── openclaw.plugin.json          # native OpenClaw manifest (skills alone run no hooks there)
├── bin/
│   └── bugfixer                  # local entry point: `bin/bugfixer doctor` / `init`
├── lib/
│   └── bugfixer/
│       ├── contract.py           # the contract schema: four §6 points, one reader
│       ├── readiness.py          # is this project ready? one answer for doctor + hook
│       └── rules.py             # the project rule: written, merged, removed
├── tests/                        # the plugin's own suite (not copied into a target)
│   ├── fixtures/
│   │   └── canonical-ledger.md   # spec §14 example, guarded for equality in the parent
│   └── test_bugfixer_*.py
├── hooks/                        # optional enforcement gate + harness matrix
│   ├── bugfixer_gate.py
│   ├── bugfixer_gate_state.py
│   ├── bugfixer_secrets.py       # secret scanner for records and diffs
│   ├── run-gate.sh               # portable preToolUse entry point (no absolute paths)
│   ├── session-start             # portable sessionStart entry point (§18.4, best-effort)
│   ├── session_start.py          # what to say, and which adapter says it
│   ├── adapters/                 # one file per harness: cursor, claude, codex, opencode, openclaw
│   ├── hooks-cursor.json         # Cursor-format hooks used by the plugin manifest
│   ├── cursor.hooks.json         # template for a project-level hook, if you wire it by hand
│   ├── verify_harnesses.py
│   └── *.json, *.ts              # adapter templates per agent
└── templates/
    ├── finding-block.md          # F<n> block to append to the task file
    └── hypothesis-block.md       # H<n> block, one format for H0 and H1…Hn
```

`SKILL.md` is the only file loaded up front. Everything else is optional tooling: the skill
works by copying this folder, and the gate is the extra layer you opt into.

**The skill is self-contained.** The installer and the gate both live inside this directory, so a
clone of this repository installs itself without any parent project.

---

## Before you install: what the agent must be able to do

The skill is instructions, not code. It can do nothing the agent cannot already do.

| Capability | Needed for | If missing |
|---|---|---|
| Edit files in the repo | writing tests, logging, the ledger | skill cannot run; nothing to fall back on |
| Run the project's test command | Phase 1 baseline, Phase 4 GREEN gate | blocked at Phase 1: no baseline means no regression check |
| Write to the ledger path | recording findings | skill stops and asks for a path |
| A search tool, if the contract allows one | Phase 3 steps 3.3–3.4 | those steps are skipped; hypotheses come from Phase 1 evidence |

A read-only agent can reproduce and hypothesise, but it cannot complete Phase 4, because that
phase requires writing a fix and rerunning the suite.

---

## Install

The format is the same everywhere: a folder named `bug-fixer` containing `SKILL.md`.
Pick the destination, then restart the session (or start a new chat) so the skill metadata
is re-read.

**Two ways in, and they install different things.** Read this before choosing, because the
difference is a working gate versus a skill with no enforcement.

| Route | What you get | Hooks |
|---|---|---|
| **Plugin** (`/add-plugin`, or a local plugin folder) | skill + manifest, managed by Cursor | wired by the manifest — **IDE only**, see the warning below |
| **Installer** (`./install.sh --target …`) | skill copied into a project or home directory | project `.cursor/hooks.json` written for you, works in **IDE and CLI** |

### Route A — plugin

Documented in Cursor's plugin reference: a plugin is a directory with a manifest and its
components, and every Cursor plugin needs `.cursor-plugin/plugin.json`. This repository ships
one at the skill root, so the skill directory *is* the plugin:

```json
{
  "name": "bug-fixer",
  "version": "3.5.4",
  "hooks": "./hooks/hooks-cursor.json"
}
```

- The root `SKILL.md` is the skill. There is deliberately **no** `skills` field: Cursor treats
  `SKILL.md` at the plugin root as a single-skill plugin only while no `skills/` directory and no
  manifest `skills` field exist. Adding one would hide the skill.
- `hooks` points at a Cursor-format hook file (`version: 1`, camelCase events). The command is
  relative (`./hooks/run-gate.sh`) because a plugin cannot embed an interpreter path that
  differs per machine. Cursor runs plugin hooks from the plugin directory for every event except
  `stop`.
- Install it with `/add-plugin` from a marketplace, or drop the directory under
  `~/.cursor/plugins/local/` for a local test.

> **Plugin hooks do not run in the Cursor CLI.** This is a documented, still-open gap: the CLI
> loads a plugin's skills and rules but ignores its hooks. If you use `cursor-agent`, add the
> hook file route below as well — that path *is* honoured by the CLI.

### Route B — installer (recommended: the only route where the gate is enforced everywhere)

The skill carries its own installer, so a clone needs nothing else:

```bash
git clone https://github.com/Dimon70007/DG-Bug-fixer.git ~/src/bug-fixer
cd ~/src/bug-fixer
./install.sh --target cursor                            # into the git checkout this clone sits in
./install.sh --target cursor --project ~/work/my-repo   # into another project
./install.sh --target home --home ~                     # ~/.cursor/skills; --home is mandatory
./install.sh --target personal                          # ~/.cursor/skills, every project
./install.sh --target all --dry-run                     # show the plan, write nothing
./install.sh --target cursor --project ~/work/my-repo --uninstall
```

**`--target home` versus `--target personal`.** Both install into a home directory, and the
difference is that `home` **requires** `--home <path>`. `personal` defaults to `~`; `home` refuses
to guess, because a machine with several users or a shared volume otherwise installs into a home
nobody chose. Use `home` when the path should be stated explicitly, `personal` for the convenience
default.

**A home install writes no hook.** There is no project root to attach it to, so the skill arrives
without enforcement and the installer says so. The gate is wired per project: either re-run the
installer with `--target cursor --project <repo>`, or copy the hook entry by hand.

**Removing it.** `--uninstall` removes the skill directory **and** this skill's entry from
`.cursor/hooks.json`, `.claude/settings.json` and `.codex/hooks.json`, leaving every other hook
untouched. This is not optional politeness: a leftover entry points at a deleted wrapper, and with
`failClosed: true` that blocks every tool call in the project — the agent reports a broken guard
rather than a missing skill.

For a project-scope target the installer also writes `<project>/.cursor/hooks.json`:

```json
{
  "version": 1,
  "hooks": {
    "sessionStart": [
      {
        "command": "\"$CURSOR_PROJECT_DIR/.cursor/skills/bug-fixer/hooks/session-start\" cursor",
        "timeout": 10
      }
    ],
    "preToolUse": [
      {
        "command": "\"$CURSOR_PROJECT_DIR/.cursor/skills/bug-fixer/hooks/run-gate.sh\"",
        "timeout": 10,
        "failClosed": true
      }
    ]
  }
}
```

`sessionStart` carries the harness id as its argument: the harness chose the adapter by
registering this file, and the adapter is the only thing that knows that harness's JSON shape.

Three details, each from Cursor's hooks documentation and each load-bearing:

1. **Project hooks resolve from the project root**, so the path is
   `.cursor/skills/…/run-gate.sh` — *not* `./hooks/…`, which Cursor would look for at
   `/hooks/…`.
2. **`failClosed: true`** turns a crash, timeout or empty output into a block instead of an
   allow. Without it a broken hook silently stops protecting anything.
3. **An existing `hooks.json` is merged, not replaced.** Other hooks in that project survive;
   only this skill's own entry is refreshed, so re-running the installer is idempotent.

A user-scope install (`--target personal`) writes no hook: there is no project root to attach
it to, and creating `.cursor/hooks.json` in an unrelated directory would be a surprise.

> The clone uses HTTPS so it works without an SSH key. Replace it with
> `git@github.com:Dimon70007/DG-Bug-fixer.git` if you have a key set up.

### What each harness gets

One gate, one wrapper, five harness wirings: **three hook-file configs** (Cursor, Claude Code,
Codex) plus **two native plugins** (OpenCode, OpenClaw). The difference between harnesses is the
**config or plugin shape**, never the gate logic — so a fix in `bugfixer_gate.py` reaches all of
them at once.

| Harness | Skill location | Hook config | How the wrapper path is resolved |
|---|---|---|---|
| Cursor | `.cursor/skills/` | `.cursor/hooks.json` → `preToolUse` | `$CURSOR_PROJECT_DIR` |
| Claude Code | `.claude/skills/` | `.claude/settings.json` → `PreToolUse` | `${CLAUDE_PROJECT_DIR}` |
| Codex | `.agents/skills/` | `.codex/hooks.json` → `PreToolUse` | `git rev-parse --show-toplevel` (Codex documents no project variable) |
| OpenCode | `.opencode/skills/` | `.opencode/plugins/bugfixer-gate/index.ts` (V2 in-process `ctx.tool.hook("execute.before")`) | plugin resolves the gate from the project; `cwd` comes from the tool call |
| OpenClaw | `<workspace>/skills/` | OpenClaw plugin `before_tool_call` under `.openclaw/extensions/bugfixer-gate/` | plugin gets `cwd`/`workdir` from the event |

No path is baked in at install time. That is deliberate: an absolute path is correct on
exactly one machine, and the failure is silent — the hook points at a file that is not
there, `failClosed` blocks every tool call, and the agent reports a broken guard.

### Where the agent learns it must check first — a rule, not a hook

The gate refuses the first unauthorised write, which is the mechanism that cannot be bypassed,
but it refuses **late**: by then the agent has read code and planned against a test command that
may not exist. So the main initialisation channel is a **rules file**, which the harness reads
itself with no hook involved:

| Harness | File | Registration |
|---|---|---|
| Cursor | `.cursor/rules/bug-fixer.mdc` | `alwaysApply: true` |
| Claude Code | `CLAUDE.md` | one-line import `@AGENTS.md` |
| Codex / OpenCode / OpenClaw | `AGENTS.md` | read from the repository root |

The block is short and runtime-first: *confirm that the installed bug-fixer runtime accepts the
project contract before the first edit, and initialise when it does not*. The operator check is
the installed skill's `bin/bugfixer doctor` entry point; a bare `bugfixer` command is not assumed
to be on shell `PATH`. It names no test command and no ledger — those are the project's answers,
held in the contract, and the check reads them. A copy in the rule would be a second place to keep
in step, and the stale copy is the one the agent would trust.

The rule is written into the **project**, not shipped inside the plugin bundle: Cursor downgrades
`alwaysApply: true` for rules that come from a plugin to "agent decides" (confirmed vendor bug, no
fix date), so a bundled rule would arrive as a suggestion. Both entry points place it —
`install.py` for the harness being installed into, and `bugfixer init` for all three files at once,
because a plugin installed from a marketplace never runs the installer and would otherwise leave
the project with a gate and no instruction. `AGENTS.md` and `CLAUDE.md` belong to the project too,
so the installer **merges** its marked block and never replaces the file; a re-install does not
stack a second copy, and `--uninstall` removes exactly the block it added. See
[`references/project-rule.md`](references/project-rule.md).

The `sessionStart` hook is registered as well, and it is **best-effort**: Cursor runs it, accepts
the JSON and does not deliver `additional_context` to the model (vendor bug since April 2026,
confirmed by Cursor staff, no ETA). Nothing depends on delivery — the rule says the same thing and
the gate enforces it. When the channel starts working, the message gains precision without any
change to the wiring.

Two harness behaviours worth knowing before you rely on this:

- **Codex has no project-directory variable** in hooks. Its own examples resolve the repo
  root with `git rev-parse --show-toplevel`, so the template does the same. A project that
  is not a git checkout has no working Codex hook — the installer says so rather than
  writing a command that silently does nothing.
- **OpenCode does not fire `tool.execute.before` for subagent calls** (`anomalyco/opencode#5894`),
  so its plugin enforces the loop for the primary agent only. This is a harness limit, not a
  configuration mistake.



### Nothing is machine-specific

The gate contains no absolute path. It finds the ledger in this order:

1. the project-local selector written by `bugfixer select <path>`;
2. `--ledger` from the adapter, when one is configured;
3. a ledger path in the hook payload, when the harness sends one;
4. **the project contract** — `Task/bug file: tasks/TASK-*.md` — resolved from the hook's working
   directory, newest match wins.

Use the installed CLI entry point for an explicit selector when several live tasks exist:

```bash
<installed-skill-root>/bin/bugfixer select tasks/TASK-095-bugfixer-opt-in-phase-gate.md
<installed-skill-root>/bin/bugfixer doctor
```

The selector is checked before fallback discovery. A missing, deleted, terminal or
out-of-project selected ledger is an explicit error rather than a silent switch to another task.
So the same installed tree works on any machine without attaching work to a guessed bug.

For a Cursor project install, `<installed-skill-root>` is
`.cursor/skills/bug-fixer`. Other harness-specific locations are listed below.

### Verifying the install

```bash
<installed-skill-root>/bin/bugfixer hooks
```

It runs the gate against a synthetic deny first, then reports one row per harness:
`verified` / `not-wired` / `not-installed` / `not-automatable` / `found-outside-path`. A harness
that is absent or needs an interactive sign-in is **not** reported as a pass — `verified denies:
0 of 5` is the honest answer on a machine where nothing was reproduced, and it is the answer this
repository reports.

`found-outside-path` exists because a binary can be installed and still be invisible:
`cursor-agent` lives in `~/.local/bin`, which is not on `PATH` by default on macOS. The verifier
says so instead of calling the harness missing.

The per-agent sections below give the destination each target means; the commands are the
same `./install.sh --target …` in every case.

### Cursor

| Scope | Path |
|---|---|
| Project | `.cursor/skills/bug-fixer/` |
| Every project | `~/.cursor/skills/bug-fixer/` |

```bash
./install.sh --target personal     # every project
./install.sh --target cursor       # the current project
```

Cursor also reads `.agents/skills/` and `~/.agents/skills/`, and the Claude and Codex
directories for compatibility. Invoke with `/bug-fixer`, or just describe a failing test and
let the description trigger it.

### Claude Code

| Scope | Path |
|---|---|
| Project | `.claude/skills/bug-fixer/` |
| Every project | `~/.claude/skills/bug-fixer/` |

```bash
./install.sh --target personal-claude     # every project
./install.sh --target claude              # the current project
```

### Codex

Official locations, per OpenAI's skill docs:

| Scope | Path |
|---|---|
| Project | `.agents/skills/bug-fixer/` (also scanned in every directory up to the repo root) |
| Every project | `$HOME/.agents/skills/bug-fixer/` |
| Admin / machine-wide | `/etc/codex/skills/bug-fixer/` |

```bash
./install.sh --target personal-agents     # every project
./install.sh --target codex               # the current project
```

Invoke with `$bug-fixer` or `/skills` to browse. Older guides mention `~/.codex/skills/`;
OpenAI's current documentation lists `.agents/skills` for repo and user scope.

### OpenCode

| Scope | Path |
|---|---|
| Project | `.opencode/skills/bug-fixer/` |
| Every project | `~/.config/opencode/skills/bug-fixer/` |

```bash
./install.sh --target personal-opencode   # every project
./install.sh --target opencode            # the current project
```

The global path is `~/.config/opencode/skills`, **not** `~/.opencode/skills`; several
third-party guides get this wrong. OpenCode also reads `.claude/skills` and `.agents/skills`
in both scopes, so an install there works for OpenCode too.

**The gate is wired for you.** A project install (`--target opencode`) also places the V2
plugin at `.opencode/plugins/bugfixer-gate/index.ts` — the only directory OpenCode
auto-discovers — and `--uninstall` removes it. No manifest edit and no manual copy:

```bash
./install.sh --target opencode --project ~/work/my-repo
# then restart OpenCode: the plugin module is read when the server starts
```

- **V2 only, and at least 2.0.29.** Before 2.0.29 a thrown hook error is logged and the tool
  call runs anyway. The plugin logs one warning and registers no hook instead of pretending
  to guard; upgrade to get enforcement.
- **MCP tools.** OpenCode names them `<server>_<tool>` with no `mcp__` prefix, so the plugin
  reads `ctx.mcp.list()` at setup and passes the declared server names to the gate. The gate
  still refuses an undeclared name that merely looks like MCP, and still refuses a write
  payload under a declared server.
- **Code Mode.** `execute` is refused: its payload is JavaScript, so the gate cannot see what
  it writes. Everything it can do is reachable through `shell`, which the gate can classify.
- **Verifying.** `bugfixer hooks` reports one row per harness; the OpenCode row is a pass only
  when the plugin is loaded, and loading happens at server start. Restart first, then check.

#### Bootstrap failures do not lock the agent out

A missing gate file, a missing `python3`, a crashing gate, or the gate's own `fail-closed`
verdict (unverified contract, unreadable ledger) means the guard is not configured, not that
the tool broke a rule. The V2 plugin logs one warning and lets the call through so the agent
can finish the setup: install the skill, run `bugfixer init`, confirm the contract. A real
refusal (`phase-ban`, `outside-project`, …) still blocks. The gate's JSON verdict carries a
machine-readable `verdict` with the rule id; harnesses that read only `permission` are
unaffected.

A clean reinstall with `--target opencode` also creates `.opencode/skills/bug-fixer/`. A project
that keeps its single source under `.cursor/skills/` should remove that generated copy, or the
two trees will drift. While the plugin is loaded, an agent cannot do it: invariant 47 forbids
writing the guard's own tree without `--dev-plugin`, and a harness hook cannot pass that flag.
The one-off exit is a script under `probes/` (invariant 51) that unloads
`.opencode/plugins/bugfixer-gate/`, performs the cleanup and restores the plugin — no operator
action is needed. Restart OpenCode to reload the module.

A **home** install (`personal-opencode`) places the skill only: there is no project to attach
the plugin to, so enforcement arrives with a project install.

### OpenClaw

| Scope | Path |
|---|---|
| Workspace (highest precedence) | `<workspace>/skills/bug-fixer/` |
| Managed / shared | `~/.openclaw/skills/bug-fixer/` |

```bash
./install.sh --target openclaw --dest ~/workspace
```

Or install from the registry or straight from Git:

```bash
openclaw skills install git:Dimon70007/DG-Bug-fixer
```

Verify and inspect:

```bash
openclaw skills list
openclaw skills info bug-fixer
openclaw skills check
```

OpenClaw snapshots eligible skills at session start, so a mid-session install appears on the
next conversation. The skills watcher normally picks up changes sooner.

**The gate needs the native plugin, not the skill folder.** OpenClaw reads Cursor and Claude bundles
for skills and metadata but **runs none of their hooks** — its `.cursor/hooks.json` handling is
detect-only. Enforcement therefore ships as `openclaw.plugin.json` plus
`hooks/openclaw-plugin.ts`, which registers `api.on("before_tool_call")` and answers in the one shape
OpenClaw documents as terminal:

```json
{ "block": true, "blockReason": "<why, in words the agent can act on>" }
```

**Not executed on a machine.** There is no OpenClaw install here, so the manifest and adapter are
written to the vendor's documented shape and tested for that shape only. Nothing in this repository
proves OpenClaw loaded the plugin or that the hook fired: the first real run is on the operator's
machine. If it misbehaves there, the adapter is the one file to read — it is deliberately the only
place the OpenClaw-specific wiring lives.

### One command for several agents

The skill's own installer (`install.py`, invoked as `./install.sh`) covers every destination
above. It is stdlib-only, so Python 3.9 is enough. Run it from a clone of this skill (or pass
`--project` / `--dest` / `--home` as documented under Route B).

```bash
./install.sh --target cursor
./install.sh --target all                              # four in-repo project targets
./install.sh --target personal                         # ~/.cursor/skills
./install.sh --target home --home ~                    # same tree; --home is mandatory
./install.sh --target openclaw --dest ~/workspace
./install.sh --target cursor --project ~/work/my-repo
```

| `--target` | Destination |
|---|---|
| `cursor` | `<project>/.cursor/skills/<id>/` |
| `codex` | `<project>/.agents/skills/<id>/` |
| `claude` | `<project>/.claude/skills/<id>/` |
| `opencode` | `<project>/.opencode/skills/<id>/` (+ gate plugin) |
| `home` | `<--home>/.cursor/skills/<id>/` — `--home` required, no silent `~` |
| `personal` | `~/.cursor/skills/<id>/` |
| `personal-agents` | `~/.agents/skills/<id>/` |
| `personal-claude` | `~/.claude/skills/<id>/` |
| `personal-opencode` | `~/.config/opencode/skills/<id>/` |
| `personal-openclaw` | `~/.openclaw/skills/<id>/` |
| `openclaw` | `<DEST>/skills/<id>/` — `--dest` required (+ extension under `.openclaw/extensions/`) |
| `all` | the four in-repo project targets only |

Unknown target, missing `--dest`/`--home` when required, or a source tree without `SKILL.md`
exits non-zero. Nothing falls back silently.

---

## Use

Automatic: describe the problem. "These tests started failing after my change" or "this
returns the wrong value for empty input" matches the description and the skill loads.

Explicit:

| Agent | How |
|---|---|
| Cursor | `/bug-fixer` |
| Claude Code | `/bug-fixer` |
| Codex | `$bug-fixer`, or `/skills` to browse |
| OpenCode | `/skills`, or name it in the prompt |
| OpenClaw | `/skill bug-fixer` |

Give it a task file to write findings into. That file becomes the ledger:

```
Use bug-fixer on tasks/TASK-123-null-deref.md
```

On a project that has no `bug-fixer.project.md` yet, the first run asks four questions and
writes one. That is expected, not friction: it is the difference between a skill that works
in your repo and one that assumes it.

The skill will not touch production code until an experiment confirms the cause. That
prohibition is the point: a fix without a confirmed cause is a guess that happens to pass
one test.

### What a run looks like

A real one, from a Metal backend bug (`MUL_MAT(tq3_1s|tq4_1s, k_v=1600)`), one iteration,
six experiments, `DONE`:

| Phase | What happened | Recorded as |
|---|---|---|
| 1 | Two cases red in ~2 s; full op sweep baselined at `1652/1654` | `F5` |
| 2 | `TQ_NO_ROTATE=1` turned both green → the codec was not at fault, the path was | `F6` |
| 2 | Same shape with `k_v=0` was already green and used the same path → **layout**, not shape | `F7` |
| 2 | Kernel takes only `(x, n)` and walks the buffer flat → needs contiguous input | `F8` |
| 2 | The MoE variant had the same missing gate, unfalsifiable by any existing test | `F9` |
| 3 | Fix: gate the branch on contiguity. `0/2`→`2/2`, sweep `1654/1654`, no new reds | `F10` |

The experiment that did the work was the third one. Before it, two hypotheses predicted the
same observation and neither could be killed. The full blocks are in the task file of the
project that ran this study; the plugin itself carries no project-specific history.

---

## Troubleshooting

| Symptom | Cause |
|---|---|
| Skill never appears | Wrong path, or `skill.md` in lowercase — the filename is case-sensitive |
| Appears after a restart only | Metadata is read at session start; that is expected |
| Not triggered automatically | The `description` must name the situation; vague descriptions are ignored |
| Duplicate name warnings | Two skills share a `name`; only one wins |
| Skill stops and asks four questions | No `bug-fixer.project.md` in the project yet — answer them once |
| Agent invents a test command | The contract is missing or has an empty `Tests` row |

Frontmatter must use spaces, not tabs, and must carry `name` and `description`. The directory
name should match `name`.

---

## Running the loop across passes

The gate stops a dishonest move inside a pass. Starting the next pass is the coordinator's job, and
there is **one** way to do it: a subagent per pass, driven by the coordinator that keeps the ledger
and performs the transition. `SKILL.md`, §"Driving the loop with a subagent", is the source.

| Step | Who |
|---|---|
| read the phase and the active hypothesis | coordinator |
| dispatch one subagent with the prompt for that phase | coordinator |
| do the pass, write the markers and the `### F<n>` record | subagent |
| run the full suite, record the exit code | coordinator |
| perform the transition the guard allows | coordinator |

**What the loop will not do.** No `sudo` — the gate refuses it before the read/write split
(§15, invariant 55), and there is no flag that lifts it. No parallel passes: two agents share one
ledger, one phase and one journal. No PRs.

**There is no headless runner.** One used to ship in `runner/`, spawning a CLI agent per pass for CI
and overnight runs. It needed a credential, it held a second copy of every phase rule — and by the end
a third copy of the edge table — and it was never executed once outside its own tests. It was removed
on 2026-11-29 rather than maintained twice (TASK-086, O-3). A run needs a session, a ledger and the
test command; the phases say where each starts and ends.

---

## Optional: enforce the loop with hooks

The rules above are text. An optional gate turns them into mechanisms: the attempt cap, the
"Phase 4 only" write ban, the required `Working on:` marker, the counter numbering, the secret
scan, and "no writes after a terminal status".

```
hooks/
├── bugfixer_gate.py         # the decision (reads a harness payload on stdin)
├── bugfixer_gate_state.py   # eight named edges; appends the run journal
├── bugfixer_journal.py      # the journal: append-only, runtime-written (spec §5.4)
├── bugfixer_secrets.py      # scanner; usable as --diff by the agent itself
├── cursor.hooks.json        # template -> .cursor/hooks.json
├── claude.settings.json     # template -> .claude/settings.json
├── codex.hooks.json         # template -> .codex/hooks.json
├── opencode/index.ts        # V2 plugin -> .opencode/plugins/bugfixer-gate/index.ts
├── opencode-plugin.ts       # V1 plugin, kept for OpenCode 1.x (not installed by default)
└── openclaw-plugin.ts       # OpenClaw plugin entry
```

### How strong is it, per harness

| Harness | Mechanism | Blocks the primary agent | Blocks subagents |
|---|---|---|---|
| Cursor | `preToolUse` + `failClosed: true` | yes | tool hooks **do** fire in subagents, but the payload carries no `agent_id`; `sessionStart` is absent in cloud agents |
| Claude Code | `PreToolUse` + `onFailure: block` | yes | **contested** — the hooks reference says they run in subagents with `agent_id`; [#88441](https://github.com/anthropics/claude-code/issues/88441) reports otherwise. Do not claim it without naming the version |
| Codex | `PreToolUse` (must be **trusted**; a changed definition is skipped until re-trusted) | yes | not documented |
| OpenCode | V2 `ctx.tool.hook("execute.before")` → `throw` | yes | **no** — see [#5894](https://github.com/anomalyco/opencode/issues/5894) |
| OpenClaw | `before_tool_call` → `{ block: true }` | yes | unknown — `spawn_agent` is gateable, the child's own calls are undocumented |

Read that table before trusting it. For the full nine-column matrix — per-harness hook shapes,
path rules, invocation syntax, tool vocabularies, each cell sourced or marked *unknown* — see
`docs/skill-harness-matrix.md` in the parent repository. It is not shipped with the skill: a
standalone clone installs only this directory, so the link would be dead there. The gate is
**strong for the primary agent** and **advisory wherever a subagent can be spawned**. Claiming
otherwise would be false.

### Two footguns the templates already handle

- **Claude Code exit `1` blocks nothing.** A crashing guard looks like permission. The template
  sets `onFailure: "block"`.
- **Cursor fails open by default** on crashes, timeouts, and non-`2` exits. The template sets
  `failClosed: true`.

### What the gate decides

| Condition | Writes denied |
|---|---|
| Ledger is a 2.1 file (`## Iteration N`, no `### H<n>`, no `Kind` field) | all, with "finish it under 2.1 or start a new ledger" |
| `STATUS: BLOCKED`, `DONE`, `PARTIAL`, `LIMIT_REACHED` in the ledger | all |
| a `STATUS:` word the gate does not know | all — an unreadable status is not "probably RUNNING" |
| Phases 1, 2, 3 and 5, target outside the contract's `Test paths:` | that write |
| Phase 4 without `Working on: H<n>` pointing at an existing hypothesis | that write |
| two `Working on:` lines, or `Attempt`/`Recheck` written as a table row | that write |
| attempt numbering with a gap, `Recheck #6`, or an 11th hypothesis (checked on a transition) | the transition |
| a secret in a `### F<n>` record | that write |
| anything unreadable (corrupt journal record, no `Test paths:`) | all, with the reason |

`A` is counted from the `Attempt <k> consumed` lines, after the last operator reset. A hook
sees tool calls, not loops, so the ledger is the only honest source. The phase cannot be
inferred at all, so it is read from the run journal — one appended record per event, written
by the state CLI and never by the agent (spec §5.4, invariants 32–36). `bugfixer state` is that
CLI; it takes the ledger first and the field second:

```bash
bugfixer state tasks/TASK-123.md           # phase, status, hypothesis
bugfixer state tasks/TASK-123.md edges     # the eight names
bugfixer state tasks/TASK-123.md advance 2 --evidence "RED + baseline + 3Q"
bugfixer state tasks/TASK-123.md advance 3 --edge DEEPEN_SAME --evidence "delta 7->2"
bugfixer state tasks/TASK-123.md status BLOCKED
```

The journal is `tasks/TASK-123.md.bugfixer.jsonl`, beside the task file and outside git
(`*.bugfixer.jsonl`). It is append-only: `advance` grows it by one line and rewrites nothing.
A write to it through a tool is refused, naming the gate as its owner — there is no phase
number for an agent to edit, which is what the old `.bugfixer.json` sidecar allowed.

The same append-only journal carries the operator's out-of-project grant. The agent only proposes
paths in phase 3; the operator runs the approval in a terminal:

```bash
bugfixer allow-outside tasks/TASK-120.md add ~/.colima
```

The verb writes one canonical `Out-of-project writes:` line inside an explicit fenced block in
the task file, appends an `out-of-project-grant` proof (`task_id` plus the versioned hash of that
line) to the journal, and re-mirrors. The gate matches the proof against the active task and lifts
the project boundary only for those paths in phase 4; system trees, sudo, the secret scan and the
`--dev-plugin` rule are untouched. An agent invocation of the verb is denied as `operator-only`,
and a near-miss line in the block fails closed. Re-mirroring refreshes the block in `main.md`
without regenerating live findings.

A phase pair with two meanings (`4→3`) **requires** `--edge`: the gate refuses to guess which
one you meant, because they differ in verdict, proof and what happens next.

### Phase-gate activation and legacy compatibility

The phase prohibition is opt-in per ledger. Pick the marker by the kind of run, not by what is
shorter to type.

| Situation | How | What stays in force |
|---|---|---|
| Developing the plugin itself, with its own gate installed in that repository | `--dev-plugin` on the gate CLI (`bugfixer gate --dev-plugin`); installed hook manifests do **not** bake this flag in | the flag is the operator's consent: a terminal selected ledger stays active instead of failing closed, reads/read-only tooling/git run, and plugin-tree and ledger-administration writes are allowed; project boundary, secret scan, phase rules and attempt caps stay in force |
| The ledger is an actual bug-fix run | a `Phase gate: on` line, on its own line, in the task file | the phase prohibition plus all independent checks |
| The ledger is an ordinary configuration, migration, or tooling task | no phase-gate marker | project boundary, secret scan, statuses, journal, and attempt limits |
| An existing ledger still carries the compatibility marker | a `Phase gate: off` line, on its own line, in the task file | everything except the phase prohibition |

**`Phase gate: on` is required for a bug-fix ledger.** A ledger that already has `FAILING TEST:`,
`BASELINE:`, an `Attempt <k> consumed` line, or a `### H<n>` hypothesis but lacks `on` receives an
explicit activation refusal for production writes. It must not silently run unprotected.

**`Phase gate: off` is compatibility-only.** It removes exactly one rule — "phases 0–3 and 5 may
not edit production code". Terminal statuses, the attempt cap, the journal, the secret scan and
the project boundary still apply (`test_the_switch_does_not_disable_the_gate` and its neighbours).
The line has to be a whole line: prose that *mentions* the switch does not trip it, because markers
are read from the start of a line. Case does not matter. New ordinary ledgers must not add `off`.

**A marker is not what lets phase 1 record its results.** The task file is writable in every
phase (invariant 31) — `## Phase 1 results`, `FAILING TEST:`, `BASELINE:`, the
clarifications, a `### H<n>` — and so are the tests phase 1 exists to write and any `*.md` document
(invariant 46). A missing marker is therefore safe for ordinary tasks and is refused explicitly for a
bug-fix ledger; `off` buys only the compatibility exception for production source
(`probes/st7_phase1_writes.py`, `probes/st7_phase_gate_off.py`).

**What the switch does not fix.** A defect in the gate itself — an unknown tool name, a broken
contract — is not a phase, so the switch does not repair it: the gate refuses with the switch on
too. That needs a fix to the gate, done with `--dev-plugin`, or removal of the hook.

**A hook that stays stuck after removal.** Delete the entry from `.cursor/hooks.json` and reload
the window: hook configuration is read when a window opens, not when a chat starts.

### Not enforced

- **Revert on degradation.** The gate cannot tell a revert from a rewrite; it can only require
  the `Revert:` line.
- **Whether a change really was a probe of the named hypothesis.** The marker is checked, the
  edit's meaning is not. A human reads that in the report.
- **Whether two target tests cover different behaviour.** The gate counts them; it does not
  judge them.
- **Whether `Resolution:` is a good criterion.** Presence is checked; quality is read.
- **That a flaky bug really got three runs.** One `ФАКТ (RED):` marker does not count repeats.
- **Subagent bypass.** Not fixable from a hook; documented above.
- **"Is this write really needed".** The gate checks paths, markers and status, not intent.

---

## Limitations, stated plainly

- **No enforcement.** The skill is text. Nothing mechanically prevents an agent from editing
  production code outside Phase 4. The prohibition is written as a hard rule in `SKILL.md` and
  repeated in the contract, which improves compliance; it does not guarantee it.
- **No counter in code unless the gate is installed.** `A >= 10` is a written instruction, not a
  mechanism — unless you install the optional hook gate (`hooks/`), which enforces the cap, the
  Phase-4-only write ban, the `Working on:` marker, the counter numbering and the secret scan for
  the primary agent. It still cannot see subagent tool calls on Claude Code or OpenCode.
- **The ledger is prose.** `H<n>` and `F<n>` blocks are markdown. The gate requires the markers a
  verdict needs, but a well-formatted block with a hollow probe behind it is still possible; the
  gate cannot tell a real experiment from a plausible narrative.
- **Not benchmarked.** No measurement of whether the skill improves fix quality against a
  baseline. The one recorded run (above) is a demonstration, not a controlled comparison.
- **Assumes a task file exists.** It needs somewhere to write findings. Projects tracked only
  in an external issue tracker need a local file convention first.
- **Cannot shorten chat prose.** The largest measured context cost is the assistant's own
  text (TASK-091 ST-1). The plugin refuses patterns (mirror, selective read, quoted refusals);
  it does not rewrite how much the agent writes in the conversation.
- **No token or call ceiling.** Cost counters (`bugfixer state … cost`) measure only; a high
  count never refuses a tool call (TASK-091 ST-5).
- **Shell can still whole-file-read.** The 400-line Read refuse (invariant 56) covers Read /
  `read_file` tools only — not `cat` / `sed` via Shell (TASK-092 ST-5 documented limit).
- **Mirror does not migrate old findings.** `bugfixer mirror` builds a fresh working ledger
  from `## Task` + the subtask table; `### F*` already only on the user file stay there
  (intentional — findings are written during the run under `.dg_bug_fixer/`).

These are the honest limits. Each is a candidate for a hook, a script, or a test — some are now
enforced, and the rest are listed rather than implied.

---

## Design notes

**Why five phases and not three.** In 2.1 the fix was written inside the hypothesis phase, so
that phase both guessed and edited — and the shortcuts it took (no "did the test actually fail"
step, no secret scan) were invisible until someone compared the two paths. Now the edit happens
in exactly one phase, so the asymmetric shortcut is impossible by construction.

**Why the invariants have a matrix, not a paragraph.** "664 tests pass" says nothing about
whether invariant 22 is one of them. `references/invariant-matrix.json` maps each of §13's 54
invariants to the tests that hold it, and names the single one no test can hold (invariant 30,
counting three runs) with its §12 reason. The check runs both ways: an unnamed test fails the
suite as loudly as an unheld invariant, so new work cannot quietly protect nothing.

**Why edges are named.** Two different reasons lead from probe back to research: all hypotheses
refuted (go find new ones), and one hypothesis partially right (deepen that one). Keyed by phase
pair, the second silently overwrote the first, and a partial verdict with a non-empty queue could
not leave Phase 4 at all. The name is the key; the pair is a field.

**Why a baseline in Phase 1.** Phase 5 asks "did I break anything". Without the list of tests
that were already red, that question cannot be answered, and every pre-existing failure
becomes indistinguishable from a regression.

**Why clarification is a precondition, not advice.** A task understood wrongly produces a
working solution to a different problem. The gate cannot judge the answers, but it can require
that the asking happened.

**Why search on evidence, not on the problem statement.** Searching `NullReferenceException at
Foo.bar` finds prior art; searching "the program crashes" does not.

**Why the ledger is the task file.** A separate debug log drifts from the task and is lost
between sessions. Findings belong where the next reader looks first.

**Why the project contract is a separate file.** The five phases are universal; the
commands are not. Baking `make test` into a skill makes it wrong in every project that does
not have a Makefile, and an agent that cannot find the mandated command improvises. A file
read at startup keeps the skill portable and makes the project-specific assumptions
reviewable, instead of invisibly encoded in prose.

---

## Version history

The plugin's version is declared in four places and they must agree: `pyproject.toml`,
`.cursor-plugin/plugin.json`, the `metadata.version` field of `SKILL.md`, and the plugin
manifest example in §"Route A". There is no test holding them together yet — the numbers were
checked by hand on 2026-12-07, which is why this section names all four instead of one.

| Version | What it is | Tag |
|---|---|---|
| **3.5.4** | Patch release: operator-approved `out-of-project-writes` block in the active task, versioned journal proof, operator-only `bugfixer allow-outside` and re-mirroring; the gate lifts the project boundary only for proved paths outside the system trees (TASK-120). Phase rules, secret scan, sudo and invariant 47 are unchanged. | untagged |
| 3.5.3 | Patch release: ambiguous / missing ledger no longer fail-closes read-only tools and retrieval MCP (TASK-102.3); remote-mutating MCP (`index_*`, `clear_*`, `add_documents`, …) still denied until a ledger is determinate; release metadata synchronized. | untagged |
| 3.5.2 | Patch release: `--dev-plugin` reaches ledger discovery, so a terminal selected ledger no longer fails closed for reads, tooling or git, and ledger creation stays available; regression tests, docs and release metadata synchronized. | untagged |
| 3.5.1 | Patch release: sibling-subtask completion before a phase advance, mirror maintenance during partial handoffs, one test-path parser shared by gate and contract reader, installer no longer ships development artifacts, OpenClaw integration, and documentation synchronized with the harness wiring. | `v3.5.1` |
| 3.5.0 | Version metadata synchronized across the package, plugin manifest, skill metadata, and documentation. | `v3.5.0` |
| **3.2.0** | The state before phase-scoped reading: five phases, four invariants added in this cycle (52–55), the skill stating why a hypothesis exists and how to ask the operator. This is the last version whose cost model is "read the whole ledger". | `v3.2.0` |
| 3.1.0 | Hypothesis purpose, question shape, the second `4→3` edge named | untagged |
| 2.1.0 | Three phases, the fix written inside the hypothesis phase | `v2.1.0` |

**Why 3.2.0 and not 4.0.0.** The next change (`tasks/TASK-089-phase-scoped-ledger-reading.md`)
introduces phase-scoped reading, which is a **contract** change and will be 4.0.0. Tagging the
state before it is what makes that comparison possible: `v3.2.0` is the baseline a 4.0.0 run can
be measured against, and a tag on the change itself would have no "before" to point at.

---

## License

MIT — see [LICENSE](LICENSE). Use it, fork it, ship it inside a commercial product.
