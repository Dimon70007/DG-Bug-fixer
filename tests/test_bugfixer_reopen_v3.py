"""A closed run can be reopened, and the refusal tells a changelog write so (TASK-086 ST-27 F2).

Measured 2026-11-29 (`probes/st27_f2f4_measure.py`) on a properly closed run:

| Route offered to the agent | What the gate answered |
|---|---|
| `CHANGELOG.md` write while `DONE` | `terminal-status` — the defect |
| `bugfixer state <ledger> status RUNNING`, then the write | **`terminal-status`** — the advice does not work |
| an edit that rewrites `STATUS: DONE` to `RUNNING` | `terminal-status` — the door is shut from inside |
| a new file under `probes/`, under `tests/` | `terminal-status` |
| the same `CHANGELOG.md` write on an *open* ledger | `allow` (the control) |

The cause is two sources of truth. §5.4 and invariant 34 say the journal is the state, but the write
ban reads the ledger's `STATUS:` **line** (:func:`bugfixer_gate.read_status`) while
`bugfixer state … status RUNNING` appends only a **journal** record — so the documented way back changes
a value nothing consults, and the markdown line can never be corrected because every write is refused.

The two halves of the fix are pinned here: the state is read from the journal when the journal holds a
status, and the refusal for a `CHANGELOG.md` write names the reopen instead of a new ledger.
"""

from __future__ import annotations

import bugfixer_helpers as jrnl
import pytest

CONTRACT = (
    "Contract version: 1\n"
    "Contract verified by: agent 2026-11-29 — pytest ran\n\n"
    "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n"
    "## Tests\n\nFull suite: pytest\nTest paths: tests/\n"
    "Coverage command: true\nMin coverage: 75\n"
)

CLOSED = "# TASK-1\n\nSTATUS: DONE\n\n## Report\n\nDone.\n"


@pytest.fixture()
def closed_run(tmp_path):
    """A run that reached phase 5 and was closed: status in the file *and* in the journal.

    Args:
        tmp_path: Per-test directory.

    Returns:
        ``(ledger, changelog)``.
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bug-fixer.project.md").write_text(CONTRACT, encoding="utf-8")
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Changelog\n", encoding="utf-8")
    ledger = tmp_path / "tasks" / "TASK-1.md"
    ledger.write_text(CLOSED, encoding="utf-8")
    jrnl.set_phase(ledger, 5, status="DONE")
    return ledger, changelog


def _decide(gate, ledger, target, content="# entry\n", **extra):
    """Ask the gate about a write.

    Args:
        gate: The gate module.
        ledger: Ledger the gate polices.
        target: File addressed.
        content: Body written.
        **extra: Additional tool arguments.

    Returns:
        The verdict.
    """
    args = {"path": str(target), "content": content}
    args.update(extra)
    return gate.decide(ledger=ledger, tool="edit", args=args, dev_plugin=True)


def test_a_closed_run_is_not_write_locked(gate, closed_run) -> None:
    """`status RUNNING` is the documented way back, so it has to change what the gate reads.

    Measured before this change: the CLI recorded `RUNNING` in the journal and every write stayed
    refused, because the ban read the markdown line and nothing could rewrite it while the ban held.

    The write asked about is the ledger's own `STATUS:` line — documentation, writable in any phase
    (§5.3) — not a code edit, which phase 5 forbids for its own reasons. That keeps this test about
    one rule: the status ban either lifts or it does not.
    """
    ledger, _ = closed_run
    assert gate.read_status(ledger.read_text(encoding="utf-8")) == "DONE"
    assert not _decide(gate, ledger, ledger).allow

    jrnl.append(ledger, event="status", status="RUNNING")

    verdict = _decide(gate, ledger, ledger)
    assert verdict.allow, (
        "the journal says RUNNING and invariant 34 makes the journal the state, so the run is open "
        f"again and its own status line can be corrected; refused with {verdict.verdict_of}: "
        f"{verdict.reason}"
    )


def test_the_journal_does_not_overrule_a_ledger_that_never_recorded_one(gate, tmp_path) -> None:
    """Without a status record the markdown line still decides — the fallback, not a hole.

    A journal exists for 3 of this repository's 128 live ledgers. If absence of a record were read as
    `RUNNING`, a run could shed its ban by deleting one line from a file it is not allowed to write.
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(CONTRACT, encoding="utf-8")
    ledger = tmp_path / "tasks" / "TASK-1.md"
    ledger.write_text(CLOSED, encoding="utf-8")
    jrnl.set_phase(ledger, 5)

    assert gate.read_status(ledger.read_text(encoding="utf-8")) == "DONE"
    verdict = _decide(gate, ledger, tmp_path / "tests" / "a.py")
    assert not verdict.allow, "a `DONE` line with no journal status must still close the run"
    assert verdict.verdict_of == "terminal-status"


def test_the_changelog_refusal_names_the_reopen_not_a_new_ledger(gate, closed_run) -> None:
    """F2: telling a finished run to start a new ledger makes the changelog an orphan."""
    ledger, changelog = closed_run
    verdict = _decide(gate, ledger, changelog)
    assert not verdict.allow
    reason = verdict.reason
    assert "Start a new ledger" not in reason, (
        "a closed run cannot publish, and the entry belongs to *this* run: a new ledger would hold "
        "the record of a task it did not do"
    )
    assert "status RUNNING" in reason, "the refusal does not name the documented way back"
    assert "STATUS:" in reason, (
        "the ledger still says DONE on disk; reopening without correcting the line leaves the file "
        "claiming a finished run"
    )


def test_the_code_refusal_is_unchanged(gate, closed_run) -> None:
    """For a code edit the old text is right: the remainder belongs to a new task."""
    ledger, _ = closed_run
    verdict = _decide(gate, ledger, ledger.parents[0] / "src" / "a.py")
    assert not verdict.allow
    assert "Start a new ledger" in verdict.reason, (
        "an edit to code in a finished run is exactly the case where a new ledger *is* the answer"
    )
    assert "status RUNNING" not in verdict.reason


def test_existing_partial_mirror_allows_ledger_maintenance(gate, closed_run) -> None:
    """A PARTIAL run keeps its existing mirror writable for remaining task work."""
    user_ledger, _ = closed_run
    mirror_root = user_ledger.parents[1] / ".dg_bug_fixer" / "tasks" / "TASK-1"
    mirror_root.mkdir(parents=True)
    mirror = mirror_root / "main.md"
    mirror.write_text(
        "# TASK-1\n\n"
        "STATUS: PARTIAL\n\n"
        "## Remaining\n\n"
        "- continue ST-2\n\n"
        "## Report\n\n"
        "Summary: partial handoff\n"
        "Root cause: recorded\n"
        "What changed: none\n"
        "Results table:\n"
        "| Test | До | После | Порог | Вывод |\n"
        "|---|---|---|---|---|\n"
        "| maintenance | 0 | 0 | 0 | recorded |\n"
        "Refuted hypotheses: none.\n"
        "Remainder: continue ST-2\n"
        "docs_changed: 0\n\n"
        "## Subtasks\n\n"
        "| # | Subtask | File | Status |\n"
        "|---|---|---|---|\n"
        "| ST-1 | continue | [ST-1.md](ST-1.md) | ⬜ open |\n",
        encoding="utf-8",
    )
    subtask = mirror_root / "ST-1.md"
    subtask.write_text("# ST-1 — continue\n", encoding="utf-8")
    (mirror_root / ".source.json").write_text("{}", encoding="utf-8")
    jrnl.set_phase(mirror, 5, status="PARTIAL")

    for target in (mirror, subtask):
        verdict = _decide(gate, mirror, target, content="# updated maintenance\n")
        assert verdict.allow, (
            f"existing mirror maintenance was refused for {target.name}: "
            f"{verdict.verdict_of}: {verdict.reason}"
        )

    for target in (user_ledger, mirror_root / "notes.txt"):
        verdict = _decide(gate, mirror, target, content="# forbidden\n")
        assert not verdict.allow, f"non-ledger target was unlocked: {target}"
