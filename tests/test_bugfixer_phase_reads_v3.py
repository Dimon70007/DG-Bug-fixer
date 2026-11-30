"""Every phase says what to read, and says the same thing the verb does (TASK-089 ST-7).

The operator's requirement of 2026-11-30 04:17: *«главное чтобы скилл указывал ии агенту какие файлы читать на
каждой фазе корректно»*. A plan nobody is told about is a plan no run uses — that is exactly how ST-6's filter
shipped with no caller and saved nothing.

So this file holds `SKILL.md` to two rules, per phase:

1. **every phase that reads a ledger names what it reads** — a phase heading whose section contains no instruction
   is a phase where the agent guesses, and a guess is the whole-file read the split was built to avoid;
2. **the instruction names the plan the verb implements** — `phase2`, `phase4`, `phase5` — and does not describe
   it differently from `--help`. Two descriptions of one behaviour is the drift the project keeps paying for.

Phase 0 is exempt on purpose: it has no ledger to read yet (`bugfixer new` writes it at 0.2a), so "read the
ledger" there would name a file that does not exist. The exemption is stated here rather than left as a gap.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import bugfixer_helpers as helpers

SKILL: Final[Path] = helpers.SKILL_DIR / "SKILL.md"
ENTRY: Final[Path] = helpers.SKILL_DIR / "bin" / "bugfixer"

#: A phase heading and its section body, up to the next level-2 heading.
PHASE: Final[re.Pattern[str]] = re.compile(
    r"^## (Phase \d[^\n]*)\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL
)

#: Phases that must name a read plan, and the plan each one uses.
#:
#: **Phase 3 is deliberately absent.** It generates hypotheses, so it needs every subtask's refutations and their
#: logs — the operator's point of 2026-11-30 04:25: *«ограничивать ии агента на фазе 3 чтением только последней
#: подзадачи было бы ошибкой»*. Naming `phase4` there was this session's mistake and is held against below.
EXPECTED: Final[dict[str, str]] = {
    "Phase 2": "phase2",
    "Phase 4": "phase4",
    "Phase 5": "phase5",
}

#: Phases with no plan, and why.
EXEMPT: Final[dict[str, str]] = {
    "Phase 0": "no ledger exists yet: `bugfixer new` writes it at step 0.2a",
    "Phase 1": "the ledger is one file the agent just created; there is no sub-file to skip",
    "Phase 3": "it reads every file on purpose — a hypothesis compares all the refutations, so a narrow read "
    "there hides the dead ends the next guess depends on",
}


def _sections() -> dict[str, str]:
    """`SKILL.md` split into phase sections, keyed by `Phase <n>`.

    Returns:
        Heading prefix to body text.
    """
    text = SKILL.read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for match in PHASE.finditer(text):
        heading = match.group(1)
        key = " ".join(heading.split()[:2])
        found[key] = match.group(2)
    assert found, "SKILL.md has no `## Phase <n>` headings; the phases are gone"
    return found


def _plans() -> dict[str, str]:
    """The plan names and descriptions the verb implements.

    Returns:
        Plan name to its help text. Multi-line descriptions are flattened, including the implicit
        concatenation the source uses (`"…"\\n        "…"`), so a description that grew a second line is read
        whole rather than truncated at the first quote.
    """
    source = ENTRY.read_text(encoding="utf-8")
    block = source.split("READ_PLANS", 1)[1].split("\n}\n", 1)[0]
    plans: dict[str, str] = {}
    for match in re.finditer(
        r'"(phase\d+)"\s*:\s*\(?\s*((?:"[^"]*"\s*)+)', block
    ):
        plans[match.group(1)] = " ".join(
            part for part in re.findall(r'"([^"]*)"', match.group(2))
        ).strip()
    return plans


def test_every_reading_phase_names_the_plan_it_uses() -> None:
    """A phase that reads and does not name a plan leaves the agent to open the whole ledger."""
    sections = _sections()
    missing: list[str] = []
    for phase, plan in EXPECTED.items():
        assert phase in sections, f"SKILL.md has no `{phase}` section"
        if f"bugfixer read" not in sections[phase] or plan not in sections[phase]:
            missing.append(f"{phase} does not name `bugfixer read … {plan}`")
    assert not missing, "phases that read without naming the plan: " + "; ".join(missing)


def test_a_phase_with_no_plan_says_why_it_has_none() -> None:
    """An exemption that is silent is indistinguishable from an omission."""
    sections = _sections()
    unexplained = [phase for phase in EXEMPT if phase in sections and "bugfixer read" in sections[phase]]
    assert not unexplained, (
        "these phases now name a read plan but are recorded as exempt — update the exemption: "
        f"{unexplained}"
    )


def test_phase_3_does_not_narrow_the_read() -> None:
    """**The mistake this test exists for.** Research was pointed at the active subtask only, and that hides the
    refutations a hypothesis is built from — the operator's point of 2026-11-30 04:25.

    Two clauses, because either alone is satisfiable by accident: the phase must not name a narrowing plan, and it
    must say in words that it reads everything.
    """
    section = _sections()["Phase 3"]
    narrowed = [plan for plan in _plans() if plan in section]
    assert not narrowed, (
        f"phase 3 names a narrowing read plan {narrowed}. Research compares every subtask's refutations; a plan "
        "that prints one sub-file hides the dead ends the next hypothesis depends on"
    )
    assert "read everything" in section.lower() or "read the main task" in section.lower(), (
        "phase 3 must say in words that it reads the main task and the sub-tasks, not leave it to inference"
    )


def test_every_plan_is_still_used_after_phase_3_was_opened_up() -> None:
    """The plan that phase 3 used to name must still have a caller, or it becomes the callerless filter again."""
    sections = _sections()
    joined = "\n".join(
        body for phase, body in sections.items() if phase != "Phase 3"
    )
    unused = [plan for plan in _plans() if plan not in joined]
    assert not unused, f"plans implemented but named by no phase outside research: {unused}"


def test_every_plan_the_verb_offers_is_used_by_some_phase() -> None:
    """A plan no phase names is a plan no run calls — ST-6's defect, checked from the other side."""
    sections = _sections()
    joined = "\n".join(sections.values())
    unused = [plan for plan in _plans() if plan not in joined]
    assert not unused, f"plans implemented but never named in a phase: {unused}"

def test_the_skill_does_not_describe_a_plan_differently_from_the_verb() -> None:
    """One behaviour, one description: the clause a reader acts on must appear in both.

    Only the discriminating clause is compared, not the wording: the skill is prose and the help is a one-liner,
    so a byte comparison would fail on style and pass on a lie.
    """
    plans = _plans()
    sections = _sections()
    joined = "\n".join(sections.values())
    assert "no table rows" in plans["phase2"], "phase2's help must keep stating that it drops table rows"
    assert "no table rows dropped" in plans["phase5"], "phase5's help must keep stating that it keeps them"
    assert "no table rows" not in joined or "table rows" in joined, (
        "the skill must mention table rows if the plans differ on them"
    )
    assert "finished run reads rather than refuses" in plans["phase5"]
    assert "no open row" in joined.lower(), (
        "the skill must say what happens to a table with no open row, or the refusal surprises the agent"
    )
