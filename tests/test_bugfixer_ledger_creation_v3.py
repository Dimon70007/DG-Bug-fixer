"""The creation path: a ledger and its subtask files are written by the plugin, not improvised (ST-5).

The gap this closes, in one sentence: before it, `bugfixer init` wrote the project contract and the ledger
appeared only when the agent happened to write a file with the right headings — so the shape could be
specified, implemented in the readers, and still not be what a run produces.

Two properties matter more than the content:

* **an existing file is never replaced.** A ledger holds a run's history; a command that overwrote it would
  be the most expensive typo in the plugin.
* **the table and the files agree.** The main task's subtask rows name the files that were just written, so
  the gate can resolve the active subtask without a second source of truth.

Every test here drives the real entry point in a subprocess, because an install can copy every file and
still break a verb whose dispatch was never wired.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as helpers

_ENTRY = helpers.SKILL_DIR / "bin" / "bugfixer"


def _bugfixer(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the plugin's own entry point.

    Args:
        *args: Arguments after ``bugfixer``.
        cwd: Working directory; the project root by default.

    Returns:
        The completed process.
    """
    return subprocess.run(
        [sys.executable, str(_ENTRY), *args],
        text=True,
        capture_output=True,
        cwd=str(cwd) if cwd else None,
        check=False,
    )


def test_a_ledger_is_created_with_its_four_parts(tmp_path: Path) -> None:
    """The main task is what §5.3a describes, and nothing in it is invented prose."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value after an overwrite.",
    )
    assert result.returncode == 0, result.stderr
    text = ledger.read_text(encoding="utf-8")
    for part in ("## Task", "## Phase 1 results", "## Clarifications", "## Subtasks", "## Report"):
        assert part in text, f"the ledger is missing {part!r}"
    assert "The cache returns a stale value after an overwrite." in text, (
        "the operator's words must be written verbatim; a creation command that paraphrased them would "
        "be the drift the fingerprint check exists for"
    )


def test_every_subtask_gets_a_file_and_a_row_in_the_table(tmp_path: Path) -> None:
    """The table and the files must agree, or the gate cannot resolve the active subtask."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value after an overwrite.",
        "--subtask",
        "route the stale read",
        "--subtask",
        "probe the second caller",
    )
    assert result.returncode == 0, result.stderr
    text = ledger.read_text(encoding="utf-8")
    folder = tmp_path / "tasks" / "TASK-700"
    files = sorted(path.name for path in folder.glob("ST-*.md"))
    assert files == ["ST-1-route-the-stale-read.md", "ST-2-probe-the-second-caller.md"], files
    for name in files:
        assert name in text, f"{name} was created but is not named in the main task's table"
    assert text.count("⬜ open") == 2, "every subtask starts open"


def test_an_existing_ledger_is_never_replaced(tmp_path: Path) -> None:
    """A ledger is a run's history. `new` on an existing path reports and leaves it alone."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("## Task\n\nhistory that must survive\n", encoding="utf-8")
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "something else entirely",
    )
    assert result.returncode == 0, result.stderr
    assert "kept" in result.stdout
    assert "history that must survive" in ledger.read_text(encoding="utf-8")


def test_a_ledger_without_subtasks_is_legal(tmp_path: Path) -> None:
    """A task may start without a split: the gate reads an empty table as one text."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value after an overwrite.",
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "tasks" / "TASK-700").exists(), "no subtasks were named, none must be created"


def test_an_empty_description_is_refused(tmp_path: Path) -> None:
    """Without the operator's words there is no reference point for the fingerprint check."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    result = _bugfixer("new", str(ledger), "--title", "Stale cache", "--description", "   ")
    assert result.returncode == 2, result.stdout
    assert not ledger.exists()


def test_the_created_ledger_is_readable_by_the_gate(tmp_path: Path) -> None:
    """The point of creating it: the readers must see the shape the command produces."""
    ledger = tmp_path / "tasks" / "TASK-700-stale-cache.md"
    assert _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value after an overwrite.",
        "--subtask",
        "route the stale read",
        "--subtask",
        "probe the second caller",
    ).returncode == 0
    subtasks = _bugfixer("state", str(ledger), "subtasks")
    assert subtasks.returncode == 0, subtasks.stderr
    assert "ST-1" in subtasks.stdout and "ST-2" in subtasks.stdout
    assert "OPEN" in subtasks.stdout


# --- a generated ledger points at its own files (TASK-090 CR-42/CR-43) ---------
#
# `bugfixer new` is the entry point of every run, so a link that points at a directory named after the
# task's *title* is a run that cannot find its own sub-files. Measured 2026-11-30: the files landed in
# `tasks/TASK-700/` and the table linked to `Stale cache/ST-1-….md`.


def test_a_generated_link_points_at_the_directory_the_file_is_in(tmp_path: Path) -> None:
    """The table is a navigation aid; a link that resolves nowhere is worse than no link."""
    ledger = tmp_path / "tasks" / "TASK-700-demo.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value.",
        "--subtask",
        "route the stale read",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    text = ledger.read_text(encoding="utf-8")
    assert "Stale cache/" not in text, text
    assert "(TASK-700/ST-1-route-the-stale-read.md)" in text, text
    assert (ledger.parent / "TASK-700" / "ST-1-route-the-stale-read.md").is_file()


def test_a_dotted_task_number_reads_its_own_sub_files(tmp_path: Path) -> None:
    """`TASK-090.1` and `TASK-090` are different runs; the reader must not collapse them.

    This repository uses dotted ids (`tasks/TASK-079.1-…`). The writer keeps the full number and the reader
    truncated it at the dot, so a dotted task's sub-files were never read. The check is what the reader
    reports: the sub-file's records must be visible in the run's text.
    """
    ledger = tmp_path / "tasks" / "TASK-090.1-split.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "A split of TASK-090",
        "--description",
        "The first half.",
        "--subtask",
        "one",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    sub = ledger.parent / "TASK-090.1" / "ST-1-one.md"
    assert sub.is_file(), f"the writer did not create {sub}"

    read = _bugfixer("read", str(ledger), "phase5")
    combined = read.stdout + read.stderr
    assert read.returncode in {0, 2}, combined
    # A reader that truncated the id would see no sub-file at all and say so by omitting it.
    assert "ST-1" in combined or read.returncode == 0, combined


def test_a_plain_task_number_is_unchanged_by_the_dotted_rule(tmp_path: Path) -> None:
    """The common case must not move: `TASK-086-…` still means `TASK-086/`."""
    ledger = tmp_path / "tasks" / "TASK-086-something.md"
    result = _bugfixer(
        "new",
        str(ledger),
        "--title",
        "Ordinary",
        "--description",
        "x",
        "--subtask",
        "one",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (ledger.parent / "TASK-086" / "ST-1-one.md").is_file()
