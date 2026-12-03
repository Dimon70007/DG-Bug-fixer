"""Tests for the bug-fixer skill (TASK-078) and its installer.

Two layers:

* **Content** - the skill tells the agent the right thing: FSM with a way back,
  a hard iteration limit, separate N/M counters, a four-part success criterion,
  and this repo's ledger/search/test conventions.
* **Installer** - copies land where they should, dry-run writes nothing, bad
  input fails closed, and permissions never grant world access.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

_SKILL_DIR = jrnl.SKILL_DIR
_HOOKS = jrnl.HOOKS
_SKILL_MD = _SKILL_DIR / "SKILL.md"
_README = _SKILL_DIR / "README.md"
_WORKFLOW = _SKILL_DIR / "references" / "workflow.md"
_CONTRACT_TEMPLATE = _SKILL_DIR / "references" / "project-contract.md"
_TEMPLATE = _SKILL_DIR / "templates" / "finding-block.md"
_INSTALL_PY = _SKILL_DIR / "install.py"
_INSTALL_SH = _SKILL_DIR / "install.sh"

_REQUIRED_SECTIONS = (
    "The iron rule",
    "The state machine",
    "Record format — mandatory",
    "The algorithm, phase by phase",
    "Phase 1",
    "Phase 2",
    "Phase 3",
    "Phase 4",
    "Phase 5",
    "Hypothesis format `### H<n>`",
    "The active hypothesis",
    "Metrics",
    "Secrets in logs",
    "Task file structure",
    "Partial fix",
    "A wrong baseline",
    "The operator report",
    "Prohibitions",
)

#: Every edge name from the spec. A skill that names seven of eight teaches an
#: automaton that cannot reach one of its exits.
_EDGE_NAMES = (
    "REPRODUCED",
    "ALREADY_TRIED",
    "FIRST_GUESS",
    "HYPOTHESIS_READY",
    "PROVEN",
    "NEXT_IN_QUEUE",
    "QUEUE_EXHAUSTED",
    "DEEPEN_SAME",
)


def _load_contract():
    """Import the contract schema module from its file path."""
    path = _SKILL_DIR / "lib" / "bugfixer" / "contract.py"
    spec = importlib.util.spec_from_file_location("bugfixer_contract_skill_test", path)
    assert spec and spec.loader, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def _load_installer():
    """Import the installer module from its file path.

    The module is registered in ``sys.modules`` before execution because it
    declares a dataclass with string annotations, which ``dataclasses`` resolves
    through the module registry.
    """
    spec = importlib.util.spec_from_file_location("install_ai_skill_test", _INSTALL_PY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def _skill_text() -> str:
    """Return the SKILL.md body."""
    return _SKILL_MD.read_text(encoding="utf-8")


def _frontmatter(text: str) -> dict[str, str]:
    """Parse the flat ``key: value`` pairs of the YAML frontmatter block.

    Only the keys this skill uses are parsed; the description may be a folded
    scalar, so continuation lines are joined.
    """
    if not text.startswith("---\n"):
        raise AssertionError("SKILL.md must start with a --- frontmatter block")
    end = text.find("\n---\n", 4)
    assert end != -1, "frontmatter block is not closed"
    block = text[4:end]

    parsed: dict[str, str] = {}
    key: str | None = None
    for line in block.splitlines():
        if not line.strip():
            continue
        if line[0] not in " \t" and ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            parsed[key] = value.strip()
        elif key and line.strip() not in {"", ">"}:
            parsed[key] = f"{parsed[key]} {line.strip()}".strip()
    return parsed


# --- content -----------------------------------------------------------------


def test_skill_directory_is_complete() -> None:
    """SKILL.md plus every referenced support file must exist."""
    for path in (_SKILL_MD, _README, _CONTRACT_TEMPLATE, _WORKFLOW, _TEMPLATE):
        assert path.is_file(), f"missing skill artefact: {path}"


def _declared_versions() -> dict[str, str]:
    """Read the version from every manifest that declares one.

    Three places, one release: the skill loader reads `SKILL.md` metadata, Cursor reads
    `.cursor-plugin/plugin.json`, and the package metadata carries `pyproject.toml`.

    Returns:
        Version string per manifest file name.
    """
    skill = re.search(r'^\s*version:\s*"?([^"\n]+)"?', _skill_text(), re.MULTILINE)
    package = re.search(
        r'^version\s*=\s*"([^"]+)"',
        (_SKILL_DIR / "pyproject.toml").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    plugin = re.search(
        r'"version"\s*:\s*"([^"]+)"',
        (_SKILL_DIR / ".cursor-plugin" / "plugin.json").read_text(encoding="utf-8"),
    )
    assert skill and package and plugin, "a manifest no longer declares a version"
    return {
        "SKILL.md": skill.group(1).strip(),
        "pyproject.toml": package.group(1).strip(),
        ".cursor-plugin/plugin.json": plugin.group(1).strip(),
    }


def test_the_declared_version_is_the_same_in_every_manifest() -> None:
    """DoD-10: a version bumped in one place is a release the harness never sees.

    The harnesses read different manifests: Cursor reads `.cursor-plugin/plugin.json`, the skill
    loader reads `SKILL.md` metadata, and the package metadata carries `pyproject.toml`. Drift is
    invisible — the plugin keeps serving the old version, and the "a version without a bump is
    invisible to the harness" rule silently stops holding.
    """
    versions = _declared_versions()
    assert len(set(versions.values())) == 1, f"versions disagree: {versions}"


def test_frontmatter_is_valid() -> None:
    """Frontmatter carries the name, a trigger description, and a version."""
    meta = _frontmatter(_skill_text())
    assert meta["name"] == "bug-fixer"
    assert len(meta.get("description", "")) > 40, "description must explain when to use the skill"
    version = _declared_versions()["SKILL.md"]
    assert version.startswith("3."), f"metadata.version is {version}, not a 3.x release"
    assert "пятифазн" in meta["description"], (
        "the description still advertises the three-phase cycle, so the skill would be "
        "chosen or skipped by a wrong trigger"
    )


def test_required_sections_present() -> None:
    """Every phase and every guard section is present."""
    text = _skill_text()
    missing = [section for section in _REQUIRED_SECTIONS if section not in text]
    assert not missing, f"SKILL.md is missing sections: {missing}"


def test_no_three_phase_scheme_survives() -> None:
    """Invariant 16: two automata in one file means the agent reads the wrong one.

    ``BACK_TO_PHASE_1`` was an edge in 2.1 and is not one in 3.0; leaving it in the
    text teaches a transition the gate rejects.
    """
    text = _skill_text()
    for stale in ("BACK_TO_PHASE_1", "трёхфазн", "Phase 3 — DECIDE", "M (эксперименты)"):
        assert stale not in text, f"SKILL.md still carries the 2.1 scheme: {stale!r}"
    assert "`1->2`, `2->1`, `2->3`, `3->1`, `3->2`" not in text


def test_all_eight_edges_are_named() -> None:
    """Invariant 1 from the agent's side: a missing name is an unreachable exit."""
    text = _skill_text()
    missing = [edge for edge in _EDGE_NAMES if edge not in text]
    assert not missing, f"SKILL.md does not name edge(s): {missing}"


def test_both_4_to_3_edges_are_distinguished() -> None:
    """The defect the split exists for: one edge for two meanings created a dead end."""
    text = _skill_text()
    assert "QUEUE_EXHAUSTED" in text and "DEEPEN_SAME" in text
    section = text[text.index("## The state machine"):text.index("## Counters and limits")]
    assert "not a duplicate" in section, "the two 4→3 edges must be explained, not just listed"
    assert "no dead ends" in section.lower(), "the verdict × queue matrix must be shown"


def test_counters_are_a_and_rechecks() -> None:
    """``A`` counts probes that reached a code change; ``R<h>`` repairs the test."""
    text = _skill_text()
    assert "`A`" in text and "`R<h>`" in text
    assert re.search(r"\|\s*`A`[^|]*\|[^|]*\|\s*\*\*10\*\*\s*\|", text), (
        "A is not capped at 10 in the counter table"
    )
    assert re.search(r"\|\s*`R<h>`[^|]*\|[^|]*\|\s*\*\*5\*\*\s*\|", text), (
        "R<h> is not capped at 5 in the counter table"
    )
    assert "does not increase `A`" in text, "Recheck must be stated as free of A"
    assert "by operator" in text, "the operator-only reset must be documented"
    assert "LIMIT_REACHED" in text


def test_every_record_marker_has_a_format_row() -> None:
    """The agent writes what it reads here; a missing marker is a transition that never opens."""
    text = _skill_text()
    section = text[
        text.index("## Record format — mandatory"):text.index("## The algorithm, phase by phase")
    ]
    required = (
        "FAILING TEST:",
        "BASELINE:",
        "Q:",
        "Clarification gap:",
        "Assumption:",
        "### H<n>",
        "### F<n>",
        "Kind",
        "#### Records",
        "Attempt <k> consumed",
        "Recheck H<n> #<k>",
        "Working on: H<n>",
        "ФАКТ (RED):",
        "ФАКТ (GREEN):",
        "ФАКТ (логи):",
        "Bug: stable",
        "ФАКТ (дельта):",
        "ФАКТ (регрессия):",
        "Revert:",
        "Secrets scan:",
        "Corner cases: none",
        "Merge:",
        "NEW INFORMATION:",
        "Resolution:",
        "STATUS:",
        "## Remaining",
        "## Report",
        "Counter reset:",
    )
    missing = [marker for marker in required if marker not in section]
    assert not missing, f"record-format table omits: {missing}"


def test_table_form_is_named_as_wrong() -> None:
    """Invariant 17b from the agent's side: the table form is invisible to the gate."""
    text = _skill_text()
    section = text[
        text.index("## Record format — mandatory"):text.index("## The algorithm, phase by phase")
    ]
    assert "The table form is an error" in section
    assert "| Attempt | 3 consumed |" in section, "the rejected example must be shown literally"


def test_working_on_is_one_pointer() -> None:
    """Finding D-8: a marker per switch reads as a log, and two lines are refused.

    Since a subtask is a file (§5.3a), the marker is **one per run** and lives in the file of the open
    subtask — not one per file, which would have meant one per subtask and made the multiplicity the
    normal case.
    """
    text = _skill_text()
    section = text[text.index("## The active hypothesis"):text.index("## Metrics")]
    assert "One per run" in section
    assert "open subtask" in section, "the section must say where the marker lives"
    assert "rewrite it in place" in section.lower()
    assert re.search(r"[Tt]wo lines", section), "the two-marker refusal must be stated"


def test_success_criterion_is_four_parts() -> None:
    """Phase 5 success lists the RED test, e2e, no regression, and clean logging."""
    text = _skill_text()
    success = text[text.index("## The `DONE` criterion"):text.index("## The operator report")]
    assert "RED set" in success
    assert "e2e" in success
    assert "baseline" in success
    assert "logs" in success


def test_ledger_forbids_a_second_file() -> None:
    """The skill must put findings in the task file and forbid DEBUG.md."""
    text = _skill_text()
    assert "DEBUG.md" in text
    assert "is not created" in text or "Do not create" in text
    assert "F<n>" in text


def test_no_forbidden_research_or_privilege_instructions() -> None:
    """The skill must not tell the agent to curl the web or run sudo.

    Search tooling is deliberately NOT named in SKILL.md any more: the skill is
    project-agnostic, so the allowed tools come from the project contract. What
    must hold is that the contract is the named source, and that no direct
    network fetch is ever suggested.
    """
    text = _skill_text()
    assert "contract" in text.lower(), (
        "SKILL.md must point at the project contract for search tooling"
    )
    for forbidden in ("curl https://", "wget https://"):
        assert forbidden not in text
    # The only mentions of sudo-like tools must be prohibitions.
    for privileged in ("sudo", "pkexec"):
        for match in re.finditer(rf".{{0,80}}{privileged}.{{0,80}}", text):
            assert "Do not run" in match.group(0) or "print the command" in match.group(0).lower(), (
                f"privileged tool {privileged} appears outside a prohibition: {match.group(0)!r}"
            )


def test_the_skill_forbids_inline_scripts_and_says_what_to_do_instead() -> None:
    """Inline scripts are refused by the gate for a measured reason, so the skill must name it.

    The gate cannot tell `print('a > b')` from `open('f','w')` without parsing the language, so
    it treats everything inside a `-c` argument as shell and refuses a `>` or `|` there. That
    produced 11 false refusals in one session, all on inline scripts (TASK-086 F26).

    A prohibition without a replacement is a trap, so the test also requires the alternative:
    write the script to a file and run it by name — and not to `logs/`, which is for output.
    """
    text = _skill_text()
    section = text.split("## Prohibitions", 1)[-1]
    assert "inline" in section, (
        "the prohibitions list must forbid inline scripts"
    )
    assert "python3 -c" in text, "the forbidden shape must be spelled out, not implied"
    assert "probes/" in text, (
        "the skill must name where a one-off probe goes"
    )
    assert "Do not create scripts in `logs/`" in text, (
        "logs/ is for output; the prohibition must say so where a reader looks for it"
    )
    assert "pytest -q" in text, (
        "a plain command must be shown as still allowed, or the ban reads as 'no shell at all'"
    )


def test_the_skill_carries_no_debugging_record() -> None:
    """The skill is read by an agent that must act, not by a maintainer reading a post-mortem.

    Operator's objection (2026-11-28 13:49): `SKILL.md` had accumulated the record of its own
    debugging — task identifiers, measurement counts, "it used to be", and defences of the gate's
    behaviour ("this is not a defect"). Those belong in the task file, which is where the run's
    evidence lives. A skill that cites its own change history is also a skill that goes stale the
    moment the next change lands, and nothing in the file says which sentences are normative.

    The check is deliberately about *kinds of content*, not about exact phrases: the defect this
    guards against grew back twice, each time in new wording.
    """
    text = _skill_text()
    patterns = {
        "task identifier": re.compile(r"\bTASK-\d{3}\b"),
        "finding identifier": re.compile(r"\bF\d{2}\b"),
        "measurement narrative": re.compile(r"(?<!\w)(?:Измерено|измерено)(?!\w)"),
        # "раньше" alone is ordinary Russian ("caught it earlier"); the history marker is the
        # past-state comparison. Measured: the first version of this guard flagged a report-field
        # description that happens to contain the word.
        "change history": re.compile(
            r"\b(?:раньше было|прежде было|было \d+\s|теперь отказывается|раньше проходил)"
        ),
        "internal symbol": re.compile(r"\b_[a-z_]{3,}\b"),
        "defence of the gate": re.compile(r"это не дефект|документированное поведение"),
    }
    found: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("#") or line.startswith("```"):
            continue
        for name, pattern in patterns.items():
            if pattern.search(line):
                found.append(f"{number} [{name}] {line.strip()[:90]}")
    assert not found, "debugging record in SKILL.md:\n" + "\n".join(found)


def test_the_skill_does_not_demonstrate_the_shape_it_forbids() -> None:
    """A command inside a fenced block is an instruction, not an illustration of a sin.

    Found while writing ST-11: the section that says "check a machine-readable file before the
    test run" showed `python3 -c "import json…"` — the very form the prohibitions list forbids
    six hundred lines earlier. Examples are copied, which is why 614 `-c` commands appear in the
    transcripts. A prohibition that its own examples contradict is not a rule but a suggestion.
    """
    text = _skill_text()
    forbidden = (
        'python3 -c "',
        "python3 -c '",
        "python3 - <<",
        'bash -c "',
        "bash -c '",
    )
    offenders: list[str] = []
    for block in re.findall(r"```bash\n(.*?)```", text, re.DOTALL):
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for shape in forbidden:
                if shape in stripped:
                    offenders.append(stripped)
    assert not offenders, (
        "the skill's own examples use the shape it forbids: " + "; ".join(offenders)
    )


def test_the_skill_does_not_promise_what_the_gate_refuses() -> None:
    """The linter steps belong to initialisation, and the skill must say so — and they must work.

    Measured history (TASK-086 ST-11): the first version of this rule put the linter setup in
    phase 4, which is a probe. The operator corrected it: initialisation is the place. Then the
    gate refused those steps during initialisation (invariant 37), so the text said "blocked
    today" — true at the time, and no longer true once the install window opened. A skill that
    describes either of those stale states is a skill that lies about the gate.
    """
    text = _skill_text()
    section = text.split("**Inline scripts are forbidden", 1)[1].split("**A probe lives until", 1)[0]
    assert "initialisation" in section, (
        "the linter steps must be placed at initialisation, not at a probe"
    )
    assert "only phase 4" not in section, (
        "configuration is not a phase-4 task: it belongs to initialisation"
    )
    assert "blocked" not in section, (
        "the install steps are executable now; the skill must not describe a blocked state"
    )
    assert "contract verified by: not yet" in section.lower(), (
        "the skill must say where the steps are permitted — the contract's own state"
    )
    # No maintainer content: the agent acts on rules and commands, it does not read a post-mortem.
    for marker in ("TASK-0", "Measured", "measured on"):
        assert marker not in section, (
            f"maintainer content in the operator-facing section: {marker!r}"
        )


def test_the_skill_says_where_run_output_goes_at_the_step_that_produces_it() -> None:
    """A rule that lives only in the prohibitions list is read after the refusal.

    Measured: within plugin sessions, 44 commands redirected a scratch file outside the project, and
    the only sentence saying where a scratch file belongs sat 26 to 86 lines away from the steps that
    produce output — in the contract chapter and in `## Prohibitions`, which is read once the gate has
    already said no. The refusal is correct; the cost is the turn.

    So the alternative is checked *inside* each phase that keeps output: a reader of the step meets it
    without turning a page, and the norm cannot be moved back into a single distant sentence without
    this failing.
    """
    text = _skill_text()
    phase_one = text[text.index("## Phase 1 — BASELINE"):text.index("## Phase 2 — ROUTE")]
    phase_three = text[text.index("## Phase 3 — RESEARCH"):text.index("## Phase 4 — PROBE")]
    phase_four = text[text.index("## Phase 4 — PROBE"):text.index("## Phase 5 — DECIDE")]

    for name, section in (
        ("phase 1", phase_one),
        ("phase 3", phase_three),
        ("phase 4", phase_four),
    ):
        assert "Raw dumps:" in section or "Raw dumps" in section, (
            f"{name} does not name the dump directory where it produces output"
        )
        assert "logs/" in section, f"{name} does not name logs/ as a destination"
    assert "refused in every phase" in phase_one, (
        "phase 1 must say that a write outside the project is refused in every phase, or the "
        "nearest alternative reads as a preference"
    )


def test_the_prohibitions_keep_the_boundary_rule_and_point_at_the_alternative() -> None:
    """The prohibitions list states the ban; it must not be the only place that does."""
    text = _skill_text()
    section = text.split("## Prohibitions", 1)[-1]
    assert "Do not write outside the open project" in section
    assert "Raw dumps:" in section, (
        "the ban must point at the permitted destination next to itself"
    )


def test_the_skill_offers_a_reader_before_the_script_route() -> None:
    """A prohibition needs the cheap alternative next to it, and the cheapest one is a tool.

    Measured 2026-11-28 (TASK-086): 16 of the 28 `phase-ban`/`inline-script` refusals were a
    `python3 -c` used to read a file — print a field, count the entries, show a slice. The skill's only
    alternative was the four-step route (write a file, lint it, run it), which is right for a program
    and absurd for "what is in this JSON". Reaching for the heavy route is what produced the next
    `-c`.

    The order matters and is checked here: a **harness tool** first (`Read`, `Grep`, `Glob`, search),
    a shell reader second, a file third. The harness tools are the ones the gate classifies as reads
    and can never refuse (`probes/st19_harness_readers.py`: all five allowed in phase 1).
    """
    text = _skill_text()
    section = text.split("**Inline scripts are forbidden", 1)[1].split(
        "**What to do instead", 1
    )[0]
    for tool_name in ("`Read`", "`Grep`", "`Glob`"):
        assert tool_name in section, (
            f"the inline-script section never offers the harness tool {tool_name}"
        )
    for reader in ("rg -n", "rg -c", "python3 -m json.tool", "head -40", "awk", "probes/<name>.py"):
        assert reader in section, f"the inline-script section never offers {reader!r}"
    assert section.index("`Read`") < section.index("rg -n"), (
        "a harness tool must come before a shell reader: it cannot be refused at all"
    )
    assert "not a program" in section or "not a secret" in section, (
        "the section must separate a question about a file from a program"
    )


def test_the_reader_table_excludes_secrets_explicitly() -> None:
    """The table names JSON fields, and a reader must not take that as licence to look up a secret.

    Operator's reading, 2026-11-29 00:17: a skill that shows `rg -n '"key"'` without a boundary reads
    as advice to hunt credentials, and the gate refusing that is not a false positive. The skill
    therefore states, in the same section, that secrets are out of scope for every reader, that only
    their configuration may be reported, and that a search query never carries one.

    Checked as content, not as wording: the prohibition, the allowed statement, and the search rule
    all have to be inside the section a reader of the reader table is looking at.
    """
    text = _skill_text()
    section = text.split("**Reach for a tool, not a program", 1)[1].split(
        "**What to do instead", 1
    )[0]
    assert "data file" in section, (
        "the table must say its examples are fields of a data file, not credentials"
    )
    assert "secrets are out of scope" in section.lower(), (
        "the reader table must exclude secrets in as many words"
    )
    assert "configured" in section, (
        "the section must allow exactly one statement about a secret — whether it is configured"
    )
    assert "search query" in section, (
        "the section must repeat the rule that a search query never carries a secret"
    )
    for forbidden in ("echo $", "print(os.environ"):
        assert forbidden not in section, (
            f"the reader section shows a way to print a value: {forbidden!r}"
        )


def test_the_tool_table_names_the_read_tools() -> None:
    """The table existed without a reading row, and that omission is what the refusals measured.

    Operator's question, 2026-11-29 00:33: was the cost of reading a file a gate defect or missing
    information? Measured: **0 of 98 refusals name a read tool** — `write` 62, `shell` 33, `delete` 3
    — and the gate allows `Read`, `Grep`, `Glob` and search in every phase
    (`probes/st19_read_tool_refusals.py`). So the gate never forbade reading; the skill's per-harness
    table listed only writing, running and web search, and an agent that reads it to learn its
    vocabulary never learns it may simply read the file.

    The rows are checked in order as well as in content: reading first, because that is the tool an
    agent reaching for `python3 -c` did not know it had.
    """
    text = _skill_text()
    section = text[
        text.index("**Tool names per environment.**") : text.index("## The state machine")
    ]
    for action in ("read a file", "find a string across files", "find files by name"):
        assert action in section, f"the tool table has no row for {action!r}"
    assert section.index("read a file") < section.index("write/modify a file"), (
        "reading must come before writing: it is the row whose absence produced the `-c` habit"
    )
    for tool_name in ("`Read`", "`Grep`", "`Glob`"):
        assert tool_name in section, f"the tool table never names {tool_name}"


def test_the_skill_says_what_still_blocks_in_phase_4() -> None:
    """Phase 4 is nearly open, and the skill must say which two things are not.

    Measured before the change (2026-11-29): 0 of 101 refusals happened in phase 4, so the rule exists
    for the next probe run rather than for the past. What the agent needs from the skill is not the
    history but the boundary: a probe may write code, run a one-off program and leave the marker out,
    while a secret and an outside write still stop it. The table is checked as content because that is
    what a reader acts on — an agent that thinks phase 4 is unrestricted will try an outside write.
    """
    text = _skill_text()
    section = text[text.index("## Phase 4 — PROBE"):text.index("**What each verdict requires:**")]
    assert "almost nothing blocks" in section, (
        "the phase-4 section must say that the rule changed, or a reader assumes the old ban"
    )
    assert "secret" in section.lower(), "the surviving secret rule must be named there"
    assert "outside the project" in section, "the surviving boundary rule must be named there"
    for open_now in ("python3 -c", "Working on:", "CHANGELOG.md"):
        assert open_now in section, (
            f"the section must name {open_now!r} among what no longer refuses a probe"
        )


def test_the_inline_script_section_scopes_the_ban_to_phase_one() -> None:
    """The ban is still a ban, and the one exception has to be where the ban is stated.

    A reader who learns the rule from the inline-script section and not from the phase-4 table must
    still learn that phase 4 is exempt; otherwise the two sections disagree about the same command.
    """
    text = _skill_text()
    section = text.split("**Inline scripts are forbidden", 1)[1].split(
        "**Reach for a tool", 1
    )[0]
    assert "phase 4" in section.lower(), "the ban must name its phase-4 exception"
    assert "phase 1" in section.lower(), "and say where it still applies"


def test_the_skill_names_the_backup_directory_and_the_stand_location() -> None:
    """Both answers of 2026-11-29 01:59 have to be where an agent looks for them.

    Measured: 13 of the 44 commands that wrote outside the project were a copy kept before an edit
    (`cp SKILL.md /tmp/SKILL.bak`), and 8 were a stand for a probe (`mktemp -d`). Both habits came from
    a skill that offered no in-project alternative, so the alternative is now part of the text — and
    checked, because a rule that moves back into a distant paragraph is the defect this guards.
    """
    text = _skill_text()
    phase_one = text[text.index("## Phase 1 — BASELINE"):text.index("## Phase 2 — ROUTE")]
    assert "backups/" in phase_one, (
        "phase 1 does not name the backup directory where an agent makes a copy before editing"
    )
    assert "logs/stands/" in text, (
        "the skill does not say where a stand lives, so `make_stand()` is the only answer and it is invisible"
    )
    assert "system directory is the one write that is refused" in text or (
        "refused whatever the phase" in text
    ), "the ban on system directories must be stated where the alternatives are given"


def test_a_probe_is_deleted_once_its_finding_has_a_test() -> None:
    """Probes are temporary by design; the skill must say when they stop being needed.

    Without this rule a probe directory only grows: the measured cost was 102 `.py` files in
    one plugin's log directory, none of them in git and none deleted afterwards.
    """
    text = _skill_text()
    assert "A probe lives until its finding has a test" in text, (
        "the skill must state that a probe expires when a test holds the claim"
    )


def test_contract_template_covers_every_required_field() -> None:
    """The template and the validator must require the same set — checked through the schema.
    The previous version looked for the words "Ledger", "Tests", "Search", "prohibitions".
    It passed while the template had no `Test paths:` at all, which is exactly the defect that
    left the gate unable to find its ledger. Comparing against the schema's field list makes
    that class of drift impossible: a field the validator requires is a field the template
    must teach.
    """
    contract = _load_contract()
    template = (_SKILL_DIR / "references" / "project-contract.md").read_text(encoding="utf-8")
    missing = [
        name
        for name, rule in contract.FIELD_POINTS.items()
        if rule.required and rule.names.search(template) is None
    ]
    assert not missing, f"the template never teaches required fields: {missing}"
    assert "bug-fixer.project.md" in template, "template does not name the lookup file"
    assert len(contract.SPEC_POINTS) == 4, "the contract must require exactly the four §6 points"


def test_skill_teaches_mirror_not_user_file_after_the_run_starts() -> None:
    """After mirror, the agent must not rewrite the operator's task to invent a new bug.

    Editing the user file mid-run moves the goalposts; the mirror is the working surface
    (including sibling subtasks under PARTIAL). The prose has to say *why*, or agents keep
    forcing Write on the user path when the gate refuses.
    """
    text = _skill_text()
    assert "Two paths: the user's file and the run's mirror" in text
    assert "moving the" in text.lower() and "goalposts" in text.lower(), (
        "SKILL.md must say why the user file stays frozen after the run starts"
    )
    assert "existing mirror" in text.lower() or "already-created" in text, (
        "SKILL.md must point PARTIAL follow-up at the existing mirror"
    )
    section = text[text.index("## Partial fix") :]
    assert "user task file" in section.lower() or "user file" in section.lower(), (
        "PARTIAL section must forbid continuing in the user file"
    )


def test_skill_is_not_pinned_to_one_repository() -> None:
    """SKILL.md must stay portable: no repo-specific commands or paths."""
    text = _skill_text()
    for marker in ("make test", "ctest", "atomic-llama", ".cursorrules", "tasks/TASK"):
        assert marker not in text, (
            f"SKILL.md hard-codes project-specific {marker!r}; it belongs in the contract"
        )


def test_referenced_paths_resolve() -> None:
    """Every file the skill points at must exist relative to the skill directory."""
    text = _skill_text()
    referenced = set(re.findall(r"`((?:references|templates)/[^`]+)`", text))
    assert referenced, "SKILL.md does not reference its support files"
    missing = sorted(rel for rel in referenced if not (_SKILL_DIR / rel).is_file())
    assert not missing, f"SKILL.md references missing files: {missing}"

def test_the_plugin_tree_carries_no_host_project_contract() -> None:
    """A plugin installed into another project must not ship this repo's answers.

    The filled contract used to live here, naming ``make test``, ``ctest -L main`` and one
    project's own rules. In someone else's repository those values are wrong, and the skill
    would read them as authoritative. Only the template may travel.
    """
    shipped = [
        path for path in _SKILL_DIR.rglob("*")
        if path.is_file() and "tests" not in path.relative_to(_SKILL_DIR).parts
    ]
    assert shipped, "the plugin tree is empty; the check would pass against nothing"
    stray = [p.relative_to(_SKILL_DIR).as_posix() for p in shipped if p.name == "repo-contract.md"]
    assert not stray, f"a filled host contract ships inside the plugin: {stray}"
    for marker in ("ctest -L main", "cluster_models"):
        hits = [
            path.relative_to(_SKILL_DIR).as_posix()
            for path in shipped
            if marker in path.read_text(encoding="utf-8", errors="replace")
        ]
        assert not hits, f"{marker!r} (this host's tooling) appears in {hits}"
    assert "DEBUG.md" in _CONTRACT_TEMPLATE.read_text(encoding="utf-8")


def test_template_defines_the_finding_block() -> None:
    """The template carries the mandatory block fields of §5.2, not 2.1's prose fields."""
    text = _TEMPLATE.read_text(encoding="utf-8")
    for field in ("Kind", "Scope", "Responds to", "Supersedes", "Iteration", "Outcome"):
        assert field in text, f"template is missing {field!r}"
    for marker in ("ФАКТ (RED):", "ФАКТ (GREEN):", "ФАКТ (логи):", "Bug: stable",
                   "Attempt <k> consumed", "Secrets scan:", "Revert:"):
        assert marker in text, f"template never shows {marker!r}"
    assert "route / research / probe" in text, "Kind's three values must be named"
    # 2.1 fields that no longer exist in the record format.
    for stale in ("Experiment", "**Consequence.**"):
        assert stale not in text, f"template still carries the 2.1 field {stale!r}"


def test_hypothesis_template_defines_the_subtask_block() -> None:
    """ST-6: one format for ``H0`` and ``H1…Hn``, with the derived status explained."""
    text = (_SKILL_DIR / "templates" / "hypothesis-block.md").read_text(encoding="utf-8")
    for field in ("Rank", "Status", "Proposed", "Origin", "Mechanism", "Prediction", "Discriminator"):
        assert field in text, f"hypothesis template is missing {field!r}"
    assert "#### Records" in text
    assert "derived" in text, "the Status field must be described as derived, not authored"
    assert "PARTIALLY" in text, "the partial-hit rule must be stated: it stays in the queue"


# --- per-harness adaptation (TASK-079.5 ST-2) --------------------------------


_HARNESSES = ("Cursor", "OpenClaw", "Claude Code", "Codex", "OpenCode")


def _code_lines(text: str) -> str:
    """Strip block and line comments so a check inspects code, not prose."""
    without_block = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return "\n".join(
        line for line in without_block.splitlines() if not line.strip().startswith("//")
    )


def test_session_start_is_wired_where_the_harness_accepts_it() -> None:
    """§18.4: `sessionStart` is registered as **best-effort**, and nothing depends on delivery.

    TASK-079.5 ST-3 declined a session-start hook for one reason: it would inject a second copy
    of the skill's name and description. That reason does not apply to injecting *setup status* —
    the plugin's own state, which no harness injects. The spec therefore reversed the decision
    (invariant 41), and this test pins the reversal: the hook is registered, and it carries the
    harness id so each harness's adapter answers in its own format.

    Best-effort is a requirement, not an excuse: `additional_context` is accepted by Cursor and
    not delivered to the model (vendor bug, April 2026 onward). A test asserting delivery would be
    asserting something this side cannot observe, and the project rule in `AGENTS.md` /
    `.cursor/rules/bug-fixer.mdc` carries the same instruction without any hook at all.
    """
    wired = {
        "cursor.hooks.json": "cursor",
        "claude.settings.json": "claude",
        "codex.hooks.json": "codex",
    }
    for name, harness in wired.items():
        text = (_HOOKS / name).read_text(encoding="utf-8")
        assert "session-start" in text, f"{name} does not wire the session-start hook"
        assert harness in text, f"{name} does not tell the hook which harness it is"
        # The gate stays wired too: it is the primary mechanism, and the rule only informs.
        assert "run-gate.sh" in text, f"{name} dropped the gate while adding the status hook"


def test_session_start_is_best_effort_and_says_so_where_it_is_read() -> None:
    """A hook whose channel is broken must say so next to itself, or it reads as working.

    The failure mode §0 names: a documented event that runs, logs, and delivers nothing looks
    exactly like a working one. The note has to be in the entry point, because that is what
    someone opens when the hook seems silent.
    """
    text = (_HOOKS / "session-start").read_text(encoding="utf-8")
    assert "best-effort" in text.lower()
    assert "additional_context" in text
    assert "no ETA" in text or "не доставляется" in text
    # And it must not refuse: informing is not enforcing.
    assert "never refuses" in text or "does not refuse" in text


def test_harnesses_without_a_context_channel_do_not_pretend_to_have_one() -> None:
    """OpenCode has no session-context hook and OpenClaw's is `before_tool_call`-shaped.

    Registering an event a harness ignores is the silent failure this whole section exists to
    avoid, so the two TypeScript adapters stay tool-hook-only, and the reason is written down.
    """
    for name in ("opencode-plugin.ts", "openclaw-plugin.ts"):
        code = _code_lines((_HOOKS / name).read_text(encoding="utf-8"))
        assert "session_start" not in code and "sessionStart" not in code, (
            f"{name} wires a session event its harness does not deliver"
        )
    opencode = (_HOOKS / "adapters" / "opencode.py").read_text(encoding="utf-8")
    assert "UnsupportedSessionContext" in opencode, (
        "the OpenCode adapter does not refuse; an empty response reads as 'project is ready'"
    )


def test_the_reversal_is_recorded_where_a_future_reader_will_find_it() -> None:
    """A reversed decision that is not written down gets re-reversed every few months.

    The reason lives in the plugin, not in a host project's task file: a reader of a clone has no
    ``tasks/`` directory, so it has to be next to the code it governs.
    """
    entry = (_HOOKS / "session-start").read_text(encoding="utf-8")
    adapters = (_HOOKS / "adapters" / "cursor.py").read_text(encoding="utf-8")
    for text in (entry, adapters):
        assert "April 2026" in text or "2026" in text, "the vendor-bug date is not recorded"
        assert "ETA" in text or "no ETA" in text, "the absence of a fix date is not recorded"
    rule = (jrnl.SKILL_DIR / "references" / "project-rule.md").read_text(encoding="utf-8")
    assert "main initialisation channel" in rule.lower(), (
        "the rules file is not described as the primary channel, so the hook looks primary"
    )

    """The behaviour rule that the gate's F5 defect taught: unknown is not "no".

    A skill that skips what it does not understand fails invisibly, and an invisible
    failure is never reported. The rule must be in the skill body, not only in the
    gate's implementation.
    """
    text = _skill_text()
    assert "## Never skip in silence" in text
    rule = text[text.index("## Never skip in silence"):text.index("## Invoking the skill")]
    assert "fail" in rule or "deny" in rule
    assert "indistinguishable" in rule, "the rule must explain why silence is the problem"
    # No silent exception: the rule used to name "deliberate inertness outside a run", which
    # meant a missing contract allowed everything. The replacement must say what to do instead,
    # or the rule reads as unenforceable and gets ignored.
    assert "inertness" not in rule, "the skill still promises a silent exception"
    assert "without a contract" in rule, "the skill does not say what happens without a contract"
    assert "bugfixer init" in rule, "the skill does not say how to create the contract"
    # And the testing half: a test that cannot fail proves nothing.
    assert "previous" in rule


def test_every_phase_ends_with_the_command_that_leaves_it() -> None:
    """ST-23: a phase that does not say how to leave itself is a phase the agent never leaves.

    Measured before this change: **0** transitions in 20 sessions, across 131 ledgers. The agent
    named phases, reasoned about them, and wrote *"I could instead `advance` to phase 4"* — and never
    called the command. The cause was in the text: each phase ended with "record what was added" and
    the transition appeared only in the state-machine chapter, more than 150 lines away, named by
    **edge** rather than by command.

    So the exit is checked per section, by the command and not by the edge name, because an edge name
    is what a reader must translate before acting. Each phase must name a call that starts with the
    CLI, and a phase whose exit is a status must say `status`.

    The sections are located by their headings, so moving the blocks into one distant chapter — the
    shape that failed — makes this fail.
    """
    text = _skill_text()
    sections = {
        "Phase 1 — BASELINE": ("## Phase 1 — BASELINE", "## Phase 2 — ROUTE"),
        "Phase 2 — ROUTE": ("## Phase 2 — ROUTE", "## Phase 3 — RESEARCH"),
        "Phase 3 — RESEARCH": ("## Phase 3 — RESEARCH", "## Phase 4 — PROBE"),
        "Phase 4 — PROBE": ("## Phase 4 — PROBE", "## Phase 5 — DECIDE"),
        "Phase 5 — DECIDE": ("## Phase 5 — DECIDE", "## Hypothesis format"),
    }
    for name, (start, end) in sections.items():
        section = text[text.index(start) : text.index(end)]
        assert "Leaving phase" in section, f"{name} never says how to leave it"
        assert "bugfixer state" in section, (
            f"{name} names no transition command: an edge name is not an instruction"
        )
    # Phase 5 has no edge out; its exit is the status, and the section must say so.
    decide = text[text.index("## Phase 5 — DECIDE") : text.index("## Hypothesis format")]
    assert "status DONE" in decide and "no edge out" in decide, (
        "phase 5 must state that it ends by a status rather than by a transition"
    )


def test_the_skill_says_who_performs_the_transition() -> None:
    """F4 of ST-23: three documents disagreed about the actor, so both sides waited.

    The spec said the runtime writes the journal; the skill gave the command and named nobody; the
    design note said the agent does it. An agent that reads "the runtime writes it" and an agent that
    reads "the gate writes it" both conclude the move is not theirs to make.

    The resolution is one sentence, and it is checked here because it is the sentence the whole
    mechanism depends on: the **agent calls**, the **gate validates and writes**.
    """
    text = _skill_text()
    section = text[text.index("## The state machine") : text.index("## Counters and limits")]
    assert "The agent calls it" in section, (
        "the skill does not say the transition is the agent's act — which is the ST-23 defect"
    )
    assert "gate" in section.split("The agent calls it", 1)[1][:400].lower(), (
        "the skill does not say the gate is what validates and records the move"
    )


def test_phase_five_publishes_before_it_closes() -> None:
    """ST-27: a run that closes before writing the changelog cannot write it at all.

    Measured 2026-11-29: phase 5 had five steps and **none** mentioned `CHANGELOG.md`. The requirement
    lived only in the spec's invariant 49, which the agent does not read in phase 5, so the run reached
    `STATUS: DONE` with the work unpublished — and `DONE` closes every write, so the changelog was then
    refused, with advice to declare `BLOCKED`.

    The guard is per-section and ordered: the publish step must exist **and** come before the status,
    because a step listed after the close is a step that cannot be performed.
    """
    text = _skill_text()
    phase = text[text.index("## Phase 5 — DECIDE") : text.index("## Hypothesis format")]
    assert "5.6" in phase, "phase 5 has no publication step"
    assert "CHANGELOG.md" in phase, "phase 5 never names the changelog it must write"
    assert "docs_changed:" in phase, (
        "phase 5 does not say how to record that no documentation was affected"
    )
    # Order: publish before the status, in both the step table and the leaving block.
    assert phase.index("5.6") < phase.index("Leaving phase 5"), (
        "the publication step is listed after the phase's exit"
    )
    leaving = phase[phase.index("Leaving phase 5") :]
    assert "publish" in leaving.lower(), "the exit block does not say to publish first"
    assert leaving.lower().index("publish") < leaving.index("status DONE"), (
        "the exit block puts the status before publication — the exact defect this pins"
    )


def test_the_skill_does_not_send_a_finished_run_to_a_new_ledger_for_a_changelog() -> None:
    """The refusal text told the agent to start a new ledger, and it did.

    Recorded so the wording cannot come back: a closed run cannot publish, so the advice for that
    situation is to reopen and publish, never to abandon the run's own record.
    """
    text = _skill_text()
    phase = text[text.index("## Phase 5 — DECIDE") : text.index("## Hypothesis format")]
    assert "status RUNNING" in phase, (
        "phase 5 does not name the documented way back into a closed run"
    )


def test_skill_has_no_silent_fallbacks_in_its_own_instructions() -> None:
    """The skill must not tell the agent to guess when a value is missing."""
    text = _skill_text()
    body = text[text.index("## Phase 0"):]
    for hedge in ("if you cannot find it — use", "take by default", "if not stated, take"):
        assert hedge not in body, f"SKILL.md suggests guessing: {hedge!r}"


def test_invocation_table_covers_every_harness() -> None:
    """An operator reading only SKILL.md must learn how to invoke it where they are."""
    text = _skill_text()
    section = text[
        text.index("## Invoking the skill in each environment"):text.index("## The state machine")
    ]
    missing = [harness for harness in _HARNESSES if harness not in section]
    assert not missing, f"invocation table omits harness(es): {missing}"


def test_invocation_syntax_matches_the_matrix() -> None:
    """Each harness's documented syntax is named, not a shared guess.

    Cursor and Claude use `/name`, OpenClaw and Codex use `$name`, OpenCode loads
    the skill through a tool. Copying one harness's syntax into another is exactly
    the mistake this table exists to prevent.
    """
    section = _skill_text()[
        _skill_text().index("## Invoking the skill in each environment") : _skill_text().index(
            "## The state machine"
        )
    ]
    rows = {
        line.split("|")[1].strip(): line
        for line in section.splitlines()
        if line.startswith("| ") and line.count("|") >= 3
    }
    # Cursor: slash-prefix command palette, then the skill name from the list.
    assert "`/`" in rows["Cursor"]
    assert "`bug-fixer`" in rows["Cursor"]
    # Claude Code: the skill name *is* the command.
    assert "/bug-fixer" in rows["Claude Code"]
    # OpenClaw and Codex use the dollar-prefix mention form, not a slash command.
    assert "$bug_fixer" in rows["OpenClaw"]
    assert "/skills" in rows["Codex"]
    assert "$" in rows["Codex"]
    # OpenCode has no command form documented; the model loads it through a tool.
    assert "`skill`" in rows["OpenCode"]


def test_search_fallback_is_a_normal_mode_not_a_failure() -> None:
    """A harness with no search tool must skip step 3.3/3.4 without calling it degradation."""
    text = _skill_text()
    step = text[text.index("## Phase 3 — RESEARCH"):text.index("## Phase 4 — PROBE")]
    assert "skip" in step.lower()
    assert "normal mode" in step
    # "Degradation" may only appear as a negation: framing a skipped step as a
    # failure pushes the agent to fake a search to look diligent.
    for match in re.finditer(r".{0,40}[Dd]egrad.{0,20}", step):
        assert "not degradation" in match.group(0).lower(), (
            f"phase 3 frames a skipped search as degradation: {match.group(0)!r}"
        )


def test_no_harness_specific_tool_name_is_used_as_an_instruction() -> None:
    """Tool names may only appear in the mapping table, never inside a step.

    Phase text says "write the file" or "run the suite". A step that says `Bash`
    is a step that silently does not apply on four harnesses out of five.
    """
    text = _skill_text()
    body = text[text.index("## The state machine"):]
    for tool in ("`Bash`", "`Shell`", "`apply_patch`", "`WebSearch`", "`WebFetch`"):
        assert tool not in body, (
            f"phase instructions name the harness tool {tool}; put it in the mapping table"
        )


def test_fsm_surface_is_the_eight_edge_automaton() -> None:
    """The adaptation may add vocabulary; the automaton itself is fixed by the spec.

    This replaces TASK-079.5's "phases stay put" check: 3.0 deliberately changes the
    automaton, so the guard now pins the *new* surface instead of the old one.
    """
    text = _skill_text()
    for phase in (
        "## Phase 1 — REPRODUCE",
        "## Phase 2 — HYPOTHESIZE & PROBE",
        "## Phase 3 — DECIDE",
    ):
        # 2.1 headings are gone; the phase numbering now lives in the algorithm table.
        assert phase not in text, f"stale phase heading survived: {phase}"
    for phase in ("## Phase 1 — BASELINE", "## Phase 2 — ROUTE", "## Phase 3 — RESEARCH",
                  "## Phase 4 — PROBE", "## Phase 5 — DECIDE"):
        assert phase in text, f"phase section missing: {phase}"
    for outcome in ("`DONE`", "`PARTIAL`", "`LIMIT_REACHED`", "`BLOCKED`"):
        assert outcome in text, f"outcome removed: {outcome}"
    # Must name the closed exit, not merely contain the letter sequence "no" from the index phrase.
    closed = text[text.index("There are no edges out of phase 5") :][:120].lower()
    assert "status" in closed or "terminal" in closed or "done" in closed, (
        "phase-5 exit prose must say how the run ends, not only that there is no edge"
    )


# --- installer ---------------------------------------------------------------


def _run_installer(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the skill's own shell wrapper, so the real CLI contract is exercised."""
    return subprocess.run(
        ["bash", str(_INSTALL_SH), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def test_installer_lives_inside_the_skill() -> None:
    """The installer must be part of the skill: a clone alone has to install itself.

    Before this, the installer lived in a parent project, so cloning the skill
    repository on its own left the operator with nothing to run.
    """
    assert _INSTALL_PY.is_file(), "install.py must live in the skill directory"
    assert _INSTALL_SH.is_file(), "install.sh must live in the skill directory"
    # The claim is that the installer works from a clone, so prove it from the clone side:
    # nothing it needs may live above the plugin directory.
    assert _INSTALL_PY.read_text(encoding="utf-8").count("skills/bug-fixer") == 0, (
        "the installer refers to a parent layout; a standalone clone has no parent"
    )


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    """--dry-run reports the plan and leaves the filesystem untouched.

    Measured in a scratch project rather than in whichever repository holds the tests: the
    plugin must behave the same in a clone, where no ``.cursor/skills`` exists to compare.
    """
    before = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    result = _run_installer("--target", "cursor", "--project", str(tmp_path), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "would copy SKILL.md" in result.stdout
    after = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert before == after


def test_installer_is_not_copied_into_itself(tmp_path: Path) -> None:
    """Copying install.py into the target would create a nested duplicate installer.

    Run against an explicit scratch project: a project-scope target needs one, and a clone
    of the plugin has no repository above it to fall back on.
    """
    result = _run_installer("--target", "cursor", "--project", str(tmp_path), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "would copy install.py" not in result.stdout
    assert "would copy install.sh" not in result.stdout


def test_unknown_target_fails_closed() -> None:
    """An unknown target exits non-zero and names the known ones."""
    result = _run_installer("--target", "nope")
    assert result.returncode == 2
    assert "unknown target" in result.stderr
    assert "cursor" in result.stderr


def test_openclaw_requires_explicit_dest() -> None:
    """openclaw never guesses a home directory."""
    result = _run_installer("--target", "openclaw")
    assert result.returncode == 2
    assert "--dest" in result.stderr


def test_all_is_project_scope_only(tmp_path: Path) -> None:
    """'all' covers the targets a repository carries, never $HOME or openclaw."""
    module = _load_installer()
    plans = module.build_plans(["all"], project=str(tmp_path))
    assert {plan.target for plan in plans} == {"cursor", "codex", "claude", "opencode"}
    for plan in plans:
        assert plan.target not in module._HOME_TARGETS
        assert tmp_path in plan.destination.parents


def test_openclaw_with_dest_lands_under_skills(tmp_path: Path) -> None:
    """With --dest, openclaw installs into <dest>/skills/<id>/."""
    result = _run_installer("--target", "openclaw", "--dest", str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "skills" / "bug-fixer" / "SKILL.md").is_file()
    assert (tmp_path / "skills" / "bug-fixer" / "references" / "workflow.md").is_file()


def test_install_is_idempotent_and_prunes_stale(tmp_path: Path) -> None:
    """A second run refreshes files and removes ones no longer in the source."""
    dest_root = tmp_path / "ws"
    dest_root.mkdir()
    args = ("--target", "openclaw", "--dest", str(dest_root))

    first = _run_installer(*args)
    assert first.returncode == 0, first.stderr

    stale = dest_root / "skills" / "bug-fixer" / "references" / "obsolete.md"
    stale.write_text("stale\n", encoding="utf-8")

    second = _run_installer(*args)
    assert second.returncode == 0, second.stderr
    assert not stale.exists(), "stale file was not pruned"
    assert "prune references/obsolete.md" in second.stdout


def test_destination_file_conflict_fails_closed(tmp_path: Path) -> None:
    """A destination that exists as a file is refused, not overwritten."""
    dest_root = tmp_path / "ws"
    (dest_root / "skills").mkdir(parents=True)
    (dest_root / "skills" / "bug-fixer").write_text("not a directory\n", encoding="utf-8")

    result = _run_installer("--target", "openclaw", "--dest", str(dest_root))
    assert result.returncode == 2
    assert "not a directory" in result.stderr


def test_installed_permissions_grant_no_world_access(tmp_path: Path) -> None:
    """Dirs stay <= 770 and files <= 660, everywhere in the installed tree (repo rule 5.9).

    The check walks the whole destination, not just ``hooks/``: the plugin's own tree grows
    (``lib/`` arrived with the CLI), and a directory nobody remembered to clamp ships
    world-readable. That is how ``lib/`` was caught at 0755.
    """
    dest_root = tmp_path / "ws"
    dest_root.mkdir()
    result = _run_installer("--target", "openclaw", "--dest", str(dest_root))
    assert result.returncode == 0, result.stderr

    skill_dir = dest_root / "skills" / "bug-fixer"
    offenders: list[str] = []
    for path in skill_dir.rglob("*"):
        mode = path.stat().st_mode & 0o777
        if mode & 0o007:
            offenders.append(f"{path.relative_to(skill_dir)} grants world access ({oct(mode)})")
        elif path.is_dir() and mode > 0o770:
            offenders.append(f"{path.relative_to(skill_dir)} dir mode {oct(mode)} exceeds 770")
    assert not offenders, offenders


def test_the_plugin_tests_are_not_installed(tmp_path: Path) -> None:
    """The plugin's own tests live in its tree, and must not travel into a project.

    They moved in for portability (TASK-085 stage 1): a clone has to be able to test
    itself. An install is a different thing — it drops a copy of the suite, and its
    fixtures, into a directory the agent reads, where they are dead weight and a second
    copy to keep in step.
    """
    dest_root = tmp_path / "ws"
    dest_root.mkdir()
    result = _run_installer("--target", "openclaw", "--dest", str(dest_root))
    assert result.returncode == 0, result.stderr

    installed = dest_root / "skills" / "bug-fixer"
    assert (installed / "SKILL.md").is_file(), "the install is empty; the check would pass anyway"
    stray = sorted(
        path.relative_to(installed).as_posix()
        for path in installed.rglob("*")
        if path.name in {"tests", "pyproject.toml", "conftest.py"} or "fixtures" in path.parts
    )
    assert not stray, f"test scaffolding was installed into the project: {stray}"


def test_wrapper_contains_no_inline_python() -> None:
    """The shell wrapper only forwards argv (repo rule 5.4)."""
    text = _INSTALL_SH.read_text(encoding="utf-8")
    assert "python3 -c" not in text
    assert "python -c" not in text
    assert "<<" not in text
    assert _INSTALL_PY.name in text


def test_installer_has_no_python_syntax_errors() -> None:
    """The installer must compile under the repo interpreter."""
    result = subprocess.run(
        [sys.executable, "-m", "py_compile", str(_INSTALL_PY)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_skill_id_comes_from_frontmatter_not_the_directory() -> None:
    """A clone can be named anything; the installed folder must still be the skill id."""
    module = _load_installer()
    assert module._skill_id() == "bug-fixer"


def test_vcs_metadata_is_never_copied() -> None:
    """A clone passed as the source must not ship its history into the skill."""
    module = _load_installer()
    files = module._iter_source_files(_SKILL_DIR)
    assert Path("SKILL.md") in files
    assert not [p for p in files if ".git" in p.parts]


@pytest.mark.parametrize("target", ["cursor", "codex", "claude", "opencode"])
def test_project_targets_map_to_expected_paths(target: str, tmp_path: Path) -> None:
    """Each project-scope environment resolves to its documented directory."""
    module = _load_installer()
    plans = module.build_plans([target], project=str(tmp_path))
    assert len(plans) == 1
    plan = plans[0]
    assert plan.destination == tmp_path / module._PROJECT_TARGETS[target] / "bug-fixer"
    assert plan.source == _SKILL_DIR


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("personal", Path(".cursor") / "skills"),
        ("personal-agents", Path(".agents") / "skills"),
        ("personal-claude", Path(".claude") / "skills"),
        ("personal-opencode", Path(".config") / "opencode" / "skills"),
        ("personal-openclaw", Path(".openclaw") / "skills"),
    ],
)
def test_personal_targets_go_to_home(target: str, expected: Path) -> None:
    """User-level targets resolve under $HOME, so one install covers every project."""
    module = _load_installer()
    plans = module.build_plans([target])
    assert len(plans) == 1
    assert plans[0].destination == Path.home() / expected / "bug-fixer"


def test_opencode_global_path_is_config_not_home() -> None:
    """OpenCode's global root is ~/.config/opencode/skills, not ~/.opencode/skills."""
    module = _load_installer()
    home = Path.home()
    plans = {p.target: p.destination for p in module.build_plans(list(module._HOME_TARGETS))}
    opencode = plans["personal-opencode"]
    assert opencode == home / ".config" / "opencode" / "skills" / "bug-fixer"
    assert home / ".opencode" / "skills" not in opencode.parents


def test_readme_describes_the_automaton_the_code_implements() -> None:
    """The README is the operator's first source; drift there misleads immediately.

    This is the check that 2.1 never had: the README described three phases for a
    whole release after the gate had five. Both files are read here, so the two
    cannot diverge again without a failing test.
    """
    readme = _README.read_text(encoding="utf-8")
    skill = _skill_text()

    for edge in _EDGE_NAMES:
        assert edge in readme, f"README never names the edge {edge}"
    assert "five-phase" in readme
    for stale in ("three-phase", "BACK_TO_PHASE_1", "Phase 2 (hypothesise & probe)",
                  "Phase 3 (decide)"):
        assert stale not in readme, f"README still describes the 2.1 scheme: {stale!r}"

    # The counters named in the README must be the ones the gate implements.
    gate = _load_gate_for_counters()
    assert f"**{gate.MAX_ATTEMPTS}**" in readme, "README's A cap disagrees with the gate"
    assert f"**{gate.MAX_RECHECKS}**" in readme, "README's R<h> cap disagrees with the gate"
    assert "Phase 4" in readme and "Phase 5" in readme
    assert "Phase 4" in skill


def _load_gate_for_counters():
    """Import the gate so its constants can be compared rather than restated."""
    return _load_for_path("bugfixer_gate_readme", _HOOKS / "bugfixer_gate.py")


def _load_for_path(name: str, path: Path):
    """Import a module from a path, registering it for dataclass lookup."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def test_readme_documents_every_target() -> None:
    """The README must not drift from the installer's target table."""
    module = _load_installer()
    readme = _README.read_text(encoding="utf-8")
    missing = [target for target in module._ALL_TARGETS if f"`{target}`" not in readme]
    assert not missing, f"README does not document target(s): {missing}"


def test_the_readme_tree_lists_every_shipped_reference() -> None:
    """The structure block is how a reader finds the matrix; a stale tree hides it.

    Only `references/` is checked: it is shipped in full and every file there is something a
    reader may need. The other directories hold generated or optional files, so listing them
    exhaustively would turn the tree into a maintenance chore rather than a map.
    """
    readme = _README.read_text(encoding="utf-8")
    shipped = sorted(p.name for p in (_SKILL_DIR / "references").iterdir() if p.is_file())
    missing = [name for name in shipped if name not in readme]
    assert not missing, f"README's tree omits reference file(s): {missing}"
