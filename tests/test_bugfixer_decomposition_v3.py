"""Decomposition is flat, and a subtask that keeps winning gets broken up (ST-5, 2026-11-30 02:04).

The operator's decision, in his words: *"мы от рекурсии будем уходить, ведь подзадачи всегда создаются в
рамках решения основной задачи и гораздо лучше вместо создания подзадач для подзадач создавать подзадачи
для основной задачи, но с пометкой что они созданы для декомпозиции конкретной подзадачи, решение когда
нужно делать декомпозицию - можно после 5 попыток работы над подзадачей (5 раз перешли в подзадачу на фазе
3) предлагать ии агенту перед продолжением выполнить декомпозицию этой подзадачи"*.

Three properties, each of which fails in a different way if the rule is dropped:

* **no nesting** — `ST-<k>/ST-<m>.md` is not read, because a nested list restores the reading the split
  exists to avoid;
* **the parent is a label on a row** — `(for ST-3)` in the main task's table, not a directory;
* **five visits to one subtask produce a suggestion** — counted from the journal, which is the only place
  a visit exists, and a suggestion, never a refusal.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

import bugfixer_helpers as helpers

_GATE = helpers.HOOKS / "bugfixer_gate.py"
_JOURNAL = helpers.HOOKS / "bugfixer_journal.py"
_STATE = helpers.HOOKS / "bugfixer_gate_state.py"

MAIN = (
    "## Task\n\nThe cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n"
    "FAILING TEST: pytest tests/test_service.py -> 1 failed\n"
    "BASELINE: 1/2, red: tests/test_service.py\n\n"
    "## Subtasks\n\n"
    "| # | Subtask | File | Status |\n"
    "|---|---|---|---|\n"
    "{rows}"
    "\n## Report\nSummary: —\n"
)


def _load(name: str, path: Path):
    """Import a module from a file path, registering it for dataclass lookup."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    """The gate module under test."""
    return _load("bugfixer_gate_decomposition", _GATE)


@pytest.fixture(scope="module")
def journal():
    """The journal module under test."""
    return _load("bugfixer_journal_decomposition", _JOURNAL)


def _ledger(root: Path, rows: list[tuple[str, str, str]]) -> Path:
    """Write a main task with one table row per subtask.

    Args:
        root: Temporary directory.
        rows: ``(id, cell, status)`` per subtask.

    Returns:
        The main task path.
    """
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700.md"
    rendered = "".join(
        f"| {row_id} | {cell} | [`{row_id}.md`](TASK-700/{row_id}.md) | {status} |\n"
        for row_id, cell, status in rows
    )
    ledger.write_text(MAIN.format(rows=rendered), encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    for row_id, _cell, _status in rows:
        (subs / f"{row_id}.md").write_text(f"### F1 — work of {row_id}\n", encoding="utf-8")
    return ledger


# --- nesting is not a shape this plugin reads ---------------------------------


def test_a_nested_subtask_file_is_not_read(gate, tmp_path: Path) -> None:
    """`ST-1/ST-2.md` is a subtask of a subtask: two lists to keep in step, and a deeper read per phase."""
    ledger = _ledger(tmp_path, [("ST-1", "route the read", "⬜ open")])
    nested = tmp_path / "tasks" / "TASK-700" / "ST-1"
    nested.mkdir()
    (nested / "ST-2.md").write_text("### F2 — nested\n", encoding="utf-8")
    names = [fragment.label for fragment in gate.ledger_texts(ledger).subfiles]
    assert "ST-2.md" not in names, f"a nested subtask must not be read: {names}"
    assert "ST-1.md" in names


def test_flat_decomposition_with_a_parent_label_is_read(gate, tmp_path: Path) -> None:
    """The replacement for nesting: another row of the same table, marked `(for ST-1)`."""
    ledger = _ledger(
        tmp_path,
        [
            ("ST-1", "route the read", "⬜ open"),
            ("ST-2", "narrow the input (for ST-1)", "⬜ open"),
        ],
    )
    names = [fragment.label for fragment in gate.ledger_texts(ledger).subfiles]
    assert names == ["ST-1.md", "ST-2.md"], names


# --- the parent is a label, read from the row --------------------------------


def test_the_parent_of_a_decomposed_subtask_is_read_from_its_row(gate) -> None:
    """`(for ST-3)` is the whole mechanism: no directory, no second list, one table."""
    assert gate.texts_module.parent_of("narrow the input (for ST-3)") == "ST-3"
    assert gate.texts_module.parent_of("route the read") == ""
    assert gate.texts_module.parent_of("part 2  (for  ST-7) — with a note") == "ST-7"


def test_children_of_a_subtask_are_listed_in_table_order(gate) -> None:
    """An operator asking "what came out of ST-3" gets the rows, in the order they are worked on."""
    rows = [
        ("ST-1", "route the read"),
        ("ST-2", "narrow the input (for ST-1)"),
        ("ST-3", "narrow the output (for ST-1)"),
        ("ST-4", "something else"),
    ]
    assert gate.texts_module.children_of(rows, "ST-1") == ["ST-2", "ST-3"]
    assert gate.texts_module.children_of(rows, "ST-4") == []


# --- five visits to one subtask produce a suggestion ------------------------


def test_five_entries_into_one_subtask_are_counted(journal, tmp_path: Path) -> None:
    """The journal is the only place a visit exists: the ledger records outcomes, not visits."""
    ledger = tmp_path / "TASK-700.md"
    ledger.write_text("## Task\nx\n", encoding="utf-8")
    for _ in range(5):
        journal.append_event(
            ledger, event="advance", why="back to research", **{"from": 4, "to": 3, "subtask": "ST-1"}
        )
    journal.append_event(
        ledger, event="advance", why="another subtask", **{"from": 4, "to": 3, "subtask": "ST-2"}
    )
    journal.append_event(ledger, event="advance", why="forward", **{"from": 3, "to": 4, "subtask": "ST-1"})
    events = journal.read_events(ledger)
    assert journal.entries_into(events, "ST-1") == 5
    assert journal.entries_into(events, "ST-2") == 1


def test_the_state_cli_suggests_decomposition_after_five_visits(tmp_path: Path) -> None:
    """The suggestion is printed with the subtask list, where a run checks what is still open."""
    ledger = _ledger(
        tmp_path,
        [("ST-1", "route the read", "⬜ open"), ("ST-2", "another (for ST-1)", "⬜ open")],
    )
    for _ in range(5):
        helpers.append(
            ledger, event="advance", why="back to research", **{"from": 4, "to": 3, "subtask": "ST-1"}
        )
    result = subprocess.run(
        [sys.executable, str(_STATE), str(ledger), "subtasks"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "consider decomposing" in result.stdout, result.stdout
    assert "for ST-1" in result.stdout, "the parent label must be shown with the row"
    assert "ST-2" in result.stdout


def test_the_suggestion_is_not_a_refusal(tmp_path: Path) -> None:
    """A gate that refused here would be deciding how much work a subtask is worth."""
    ledger = _ledger(tmp_path, [("ST-1", "route the read", "⬜ open")])
    for _ in range(5):
        helpers.append(
            ledger, event="advance", why="back to research", **{"from": 4, "to": 3, "subtask": "ST-1"}
        )
    result = subprocess.run(
        [sys.executable, str(_STATE), str(ledger), "subtasks"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, f"exit {result.returncode} is a refusal, not a suggestion"
    assert "consider decomposing" in result.stdout
