"""ST-21: phase 4 traces only the secret prohibition (invariant 53).

Operator's request, 2026-11-29 01:23: *"на время фазы 4 хотя бы будем отслеживать только запрет
раскрытия секретов, чтобы в этой фазе блокировок было минимально"*.

Phase 4 is the probe loop: the phase exists to **edit code**, repeatedly, in a queue of hypotheses. A
rule that costs a turn there costs it on the one action the phase is for. Measured before the change
(`probes/st20_phase4_baseline.py`): **0 of 101** recorded refusals happened in phase 4 — all 101 were
in phase 1 — so this buys nothing for the past and everything for a probe run that has not happened
yet.

**What stays in phase 4** — the two rules that are about an irreversible leak rather than about *how*
the work is written:

* **secrets** (§10, invariant 26): a value written into a record cannot be taken back;
* **the project boundary** (invariant 43): a write outside the project touches files the task does not
  own. The operator asked for "minimum blocks", and this one is kept, explicitly: a `/tmp` write is
  refused once and the agent learns it, while a leaked key is permanent.

**What is dropped in phase 4:**

* the inline-script form ban (§5.6) — it keeps an unreadable program out of the *evidence* trail, and
  phase 4 is where a one-off probe is the work;
* the phase-4 marker rules (`phase4-no-hypothesis`, `phase4-unknown-hypothesis`);
* `Attempt`-in-a-table (formatting) and the changelog evidence rule (a claim phase 5 owns).
"""

from __future__ import annotations

from pathlib import Path

import bugfixer_helpers as jrnl
import pytest


@pytest.fixture()
def phase4(project: Path) -> Path:
    """A run in phase 4 with one hypothesis, ready for a probe.

    Args:
        project: The ledger in phase 1.

    Returns:
        The ledger, now in phase 4.
    """
    text = project.read_text(encoding="utf-8")
    project.write_text(
        text
        + "\nPhase gate: on\n\n## Iteration 1\n\nWorking on: H0\n\n### H0 — the cache is not invalidated\n\n"
        "| Field | Value |\n|---|---|\n| Rank | 1 |\n| Status | derived |\n"
        "| Proposed | F1 |\n| Origin | logs |\n| Mechanism | stale entry |\n"
        "| Prediction | stale reads |\n| Discriminator | new read after write |\n\n"
        "#### Records\n- F1 → PROPOSED\n",
        encoding="utf-8",
    )
    jrnl.set_phase(project, 4)
    return project


# --- what stays -------------------------------------------------------------


def test_a_secret_is_still_refused_in_phase_4(gate, phase4: Path) -> None:
    """The one rule the operator keeps: a value written into a record is irreversible."""
    secret_shape = "password=" + "hunter2hunter2"
    verdict = gate.decide(
        ledger=phase4,
        tool="write",
        args={"file_path": str(phase4.parent / "notes.md"), "content": secret_shape},
    )
    assert not verdict.allow
    assert verdict.verdict_of == "secret-in-record", verdict.reason


def test_a_write_outside_the_project_is_still_refused_in_phase_4(gate, phase4: Path) -> None:
    """The boundary survives, and the exception is stated rather than silent.

    A probe writes inside the project or not at all: the file outside is not the task's, and the damage
    is outside the ledger where nothing reports it.
    """
    verdict = gate.decide(
        ledger=phase4, tool="write", args={"file_path": "/outside-a/scratch.py", "content": "x = 1\n"}
    )
    assert not verdict.allow
    assert verdict.verdict_of == "outside-project", verdict.reason


# --- what is dropped --------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "python3 -c \"print(1)\"",
        "python3 - <<'PY'\nprint(1)\nPY",
        "bash -c 'echo hi'",
    ],
)
def test_an_inline_script_is_allowed_in_phase_4(gate, phase4: Path, command: str) -> None:
    """A one-off program is what a probe is; the form ban costs a turn on the phase's own work.

    Measured: the ban fired 10 times, every one in phase 1, where the work is a durable instrument. In
    phase 4 the same command is a probe, run once, and the record of it is `ФАКТ (RED):` either way.
    """
    verdict = gate.decide(ledger=phase4, tool="shell", args={"command": command})
    assert verdict.allow, verdict.reason


def test_a_phase_4_edit_without_a_marker_is_allowed(gate, project: Path) -> None:
    """The marker rules cost a turn before the first edit and are dropped here.

    Invariant 27 still asks for `Working on: H<n>` and §4 still says the record must show what was done;
    the gate no longer refuses the edit for the marker's absence.
    """
    jrnl.set_phase(project, 4)
    verdict = gate.decide(
        ledger=project, tool="write", args={"file_path": "src/a.py", "content": "x = 2\n"}
    )
    assert verdict.allow, verdict.reason


def test_a_phase_4_edit_naming_a_missing_hypothesis_is_allowed(gate, phase4: Path) -> None:
    """`Working on: H9` with no `### H9` is a bookkeeping error, not a reason to refuse the probe."""
    text = phase4.read_text(encoding="utf-8").replace("Working on: H0", "Working on: H9")
    phase4.write_text(text, encoding="utf-8")
    verdict = gate.decide(
        ledger=phase4, tool="write", args={"file_path": "src/a.py", "content": "x = 2\n"}
    )
    assert verdict.allow, verdict.reason


def test_phase4_plugin_tree_write_requires_dev_plugin(gate, phase4: Path) -> None:
    """Plugin code remains protected even while a normal probe is running."""
    args = {"file_path": "skills/bug-fixer/hooks/changed.py", "content": "x = 2\n"}

    denied = gate.decide(ledger=phase4, tool="write", args=args)
    allowed = gate.decide(ledger=phase4, tool="write", args=args, dev_plugin=True)

    assert not denied.allow
    assert "dev-plugin" in denied.reason
    assert allowed.allow, allowed.reason


def test_a_marker_written_as_a_table_row_is_allowed_in_phase_4(gate, phase4: Path) -> None:
    """A formatting rule in the ledger must not stop a probe."""
    text = phase4.read_text(encoding="utf-8") + "\n| Attempt | 3 consumed |\n"
    phase4.write_text(text, encoding="utf-8")
    verdict = gate.decide(
        ledger=phase4, tool="write", args={"file_path": "src/a.py", "content": "x = 2\n"}
    )
    assert verdict.allow, verdict.reason


def test_the_changelog_claim_is_not_judged_in_phase_4(gate, phase4: Path) -> None:
    """`CHANGELOG.md` is a claim a run is finished; a probe run is not finished.

    Phase 5 owns that judgement, and an entry written during a probe has no verdict behind it yet.
    """
    verdict = gate.decide(
        ledger=phase4,
        tool="write",
        args={"file_path": str(phase4.parent / "CHANGELOG.md"), "content": "### Added\n\n- x\n"},
    )
    assert verdict.allow, verdict.reason


def test_git_conflict_resolution_can_update_a_nested_changelog(
    gate, project: Path
) -> None:
    """Git rebase bookkeeping must not be treated as publishing the project changelog."""
    project.write_text(
        project.read_text(encoding="utf-8")
        .replace("FAILING TEST: pytest -> 1 failed\n", "")
        .replace("BASELINE: 5/5\n", ""),
        encoding="utf-8",
    )
    submodule = project.parent / "atomic-llama-cpp-turboquant"
    submodule.mkdir()
    verdict = gate.decide(
        ledger=project,
        tool="shell",
        args={"command": "git checkout --theirs CHANGELOG.md"},
    )
    assert verdict.allow, verdict.reason


# --- what does not change ---------------------------------------------------


def test_phase_1_still_refuses_an_inline_script(gate, project: Path) -> None:
    """The exception is phase 4 only.

    Phase 1 is where an instrument is built and where 10 of the 10 measured refusals happened; making it
    permissive there would recreate the habit the ban was introduced for.
    """
    verdict = gate.decide(
        ledger=project, tool="shell", args={"command": "python3 -c \"print(1)\""}
    )
    assert not verdict.allow
    assert verdict.verdict_of == "inline-script"


def test_phase_1_still_refuses_a_code_edit(gate, project: Path) -> None:
    """§1 survives: no code change before phase 4, in any configuration."""
    verdict = gate.decide(
        ledger=project, tool="write", args={"file_path": "src/a.py", "content": "x = 2\n"}
    )
    assert not verdict.allow
    assert verdict.verdict_of == "phase-ban"
