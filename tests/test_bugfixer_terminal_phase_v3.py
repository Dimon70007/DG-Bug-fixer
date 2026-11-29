"""ST-23: a finished status is written by a phase that ran (invariant 54).

The defect this closes was measured, not read: a ledger carrying `STATUS: DONE` and `## Report` with
**zero** `advance` records in its journal was **allowed** (measured 2026-11-29 by a probe since
deleted, when the tests below took over its finding — SKILL.md: a probe lives until its finding has a
test). The status is the run's own claim that the automaton ran, and nothing compared the claim with
the journal — so the automaton was decorative exactly where the run takes credit for it.

That matters for the defect ST-23 diagnosed: **0 transitions in 20 sessions**, with the agent naming
phases, reasoning about them, and never calling `advance`. A skill that ends every phase with the
command is only half the fix; this refusal is the other half, because it makes a run that ignored the
command visible instead of silently finished.

Three cases, and the controls matter more than the positive:

* **positive** — `DONE`/`PARTIAL` before phase 5 is refused, and the refusal names the phase and the
  edge out of it (§0: advice that cannot be followed is a wrong answer);
* **negative** — the same claim at phase 5, and the same claim when the CLI wrote it, are allowed, so
  the rule is about a journal that never moved and not about terminal statuses in general;
* **control** — `BLOCKED` and `LIMIT_REACHED` stay writable from any phase, because §9 says they are,
  and a rule that swallowed them would break the exit an operator needs.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

_STATE = jrnl.HOOKS / "bugfixer_gate_state.py"

#: Enough of a ledger for the status to be the only thing under judgement.
_BODY = "# TASK-1\n\n## Task\nfix it\n\n"


def _write(gate, ledger: Path, body: str) -> object:
    """Ask the gate about writing `body` into the ledger itself.

    The claim normally *arrives* in the write, so the payload carries the new file contents: a
    gate that only read the file on disk would judge the ledger as it was before the claim.

    Args:
        gate: The gate module.
        ledger: Ledger the write targets.
        body: Contents the write would produce.

    Returns:
        The verdict.
    """
    return gate.decide(
        ledger=ledger,
        tool="write",
        args={"file_path": str(ledger), "content": body},
    )


@pytest.mark.parametrize("status", ["DONE", "PARTIAL"])
@pytest.mark.parametrize("phase", [1, 2, 3, 4])
def test_a_finished_status_before_phase_five_is_refused(
    gate, project: Path, status: str, phase: int
) -> None:
    """`DONE` and `PARTIAL` are the statement that the phases ran; the journal is the evidence."""
    ledger = project
    jrnl.set_phase(ledger, phase)
    extra = "\n## Remaining\n- left: nothing\n" if status == "PARTIAL" else ""
    verdict = _write(gate, ledger, _BODY + f"\nSTATUS: {status}\n{extra}\n## Report\nSummary: x\n")
    assert not verdict.allow, f"{status} was accepted at phase {phase}"
    assert verdict.verdict_of == "terminal-phase", verdict.reason
    assert f"phase {phase}" in verdict.reason, "the refusal must name the phase the run is in"


def test_the_refusal_names_a_transition_this_ledger_can_make(gate, project: Path) -> None:
    """ST-25's lesson: an advised edge that refuses is worse than no advice.

    The advice is tied to the phase, because the reachable edge differs by phase — a phase-1 run is
    told `REPRODUCED`, a phase-4 one `PROVEN`. Naming one fixed edge sends half the readers after a
    transition their ledger cannot make.
    """
    expected = {
        1: "REPRODUCED",
        2: "FIRST_GUESS",
        3: "HYPOTHESIS_READY",
        4: "PROVEN",
    }
    for phase, edge in expected.items():
        jrnl.set_phase(project, phase)
        verdict = _write(gate, project, _BODY + "\nSTATUS: DONE\n\n## Report\nSummary: x\n")
        assert edge in verdict.reason, (
            f"a phase-{phase} run is not told the edge it can take: {verdict.reason}"
        )


def test_the_same_claim_at_phase_five_is_allowed(gate, project: Path) -> None:
    """The negative: the rule is the phase, not the words `STATUS: DONE`.

    Without this, a gate that refused every terminal claim would pass the positive and break the
    automaton's only exit.
    """
    jrnl.set_phase(project, 5)
    verdict = _write(
        gate, project, _BODY + "\nSTATUS: DONE\n\n## Report\nSummary: x\n"
    )
    assert verdict.allow, verdict.reason


def test_a_blocked_and_a_spent_cap_stay_writable_anywhere(gate, project: Path) -> None:
    """The control: §9 gives `BLOCKED` any phase and no preconditions, and the cap is spent anywhere.

    A rule about terminal statuses that caught these two would remove the only exit a run has when
    it cannot continue — the defect §0 calls "a refusal nobody can act on".
    """
    jrnl.set_phase(project, 1)
    blocked = _write(
        gate,
        project,
        _BODY + "\nSTATUS: BLOCKED\nПричина: operator-needed\nЛоги: logs/dumps/run.log\n\n## Report\nSummary: x\n",
    )
    assert blocked.allow, blocked.reason
    assert blocked.verdict_of != "terminal-phase"

    jrnl.set_phase(project, 2)
    capped = _write(gate, project, _BODY + "\nSTATUS: LIMIT_REACHED\n\n## Report\nSummary: x\n")
    assert capped.allow, capped.reason


def test_a_document_quoting_the_status_is_not_the_run(gate, project: Path) -> None:
    """A document that quotes `STATUS: DONE` while describing history is not this run's status.

    Found by the rule refusing its own changelog: the first version read a status line out of
    whatever file was being written, so an entry describing the defect was judged as the defect.
    Invariant 17b already forbids exactly this class — "a rules table saying STATUS: BLOCKED must not
    block the task forever" — and the status belongs to the ledger alone.

    A plain note is used rather than `CHANGELOG.md`, which has its own evidence rule (§11a) and would
    make this measure that one instead.
    """
    jrnl.set_phase(project, 1)
    note = project.parent / "notes" / "history.md"
    verdict = gate.decide(
        ledger=project,
        tool="write",
        args={
            "file_path": str(note),
            "content": "### Fixed\n\na ledger with `STATUS: DONE` and an empty journal was allowed\n",
        },
    )
    assert verdict.allow, verdict.reason


def test_the_status_written_by_the_cli_ends_the_run(gate, project: Path) -> None:
    """The writer named in §9 is the CLI, and its path must not be caught by this rule.

    A run that reached phase 5 and ends through `bugfixer state … status DONE` is exactly the
    healthy case. The refusal is about a journal that never moved, so the CLI's own record is what
    distinguishes "finished" from "claimed finished".
    """
    jrnl.set_phase(project, 5)
    project.write_text(_BODY + "\nSTATUS: DONE\n\n## Report\nSummary: x\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(_STATE), str(project), "status", "DONE"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    events = [record.get("event") for record in jrnl.read(project)]
    assert "status" in events, "the CLI did not record the status event"


def test_the_cli_cannot_declare_a_phase_one_run_finished(project: Path) -> None:
    """The second writer, and the reason it needs the same rule.

    Invariant 54 on the ledger marker alone left a hole the gate itself opened: §9 names the CLI as
    the status writer, and the CLI recorded `DONE` for a run whose journal never moved (measured
    2026-11-29, with the probe deleted once this test took over its finding). A rule enforced on one
    of two writers is a rule with a documented bypass.
    """
    jrnl.set_phase(project, 1)
    project.write_text(_BODY + "\nSTATUS: DONE\n\n## Report\nSummary: x\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(_STATE), str(project), "status", "DONE"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2, "a phase-1 run declared itself finished through the CLI"
    assert "phase 5" in result.stderr, "the refusal must name the phase that owns the status"
    assert "BLOCKED" in result.stderr, "the exit that still works must be named"


def test_the_cli_still_blocks_a_run_from_any_phase(project: Path) -> None:
    """The control for the CLI rule: `BLOCKED` is available from phase 1 by §9.

    A rule that also refused this one would leave a run with no way to stop and ask the operator —
    the failure mode where the gate is strict enough to be removed.
    """
    jrnl.set_phase(project, 1)
    project.write_text(_BODY + "\nSTATUS: BLOCKED\n\n## Report\nSummary: x\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(_STATE), str(project), "status", "BLOCKED"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
