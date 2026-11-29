"""A subtask is a file: the readers and the eight edges on a split ledger (TASK-089 ST-5).

Measured before the change: 133 ledgers carry no `## Task`+`### H` shape, and the gate's readers take
one text. Moving the records into `tasks/TASK-<n>/ST-<k>.md` moves the text every guard scans, so an
edge that cannot see its marker refuses a legitimate transition — and the refusal reads like a broken
gate rather than a broken run (invariant 54).

Every test here builds a *split* ledger: the four parts in the main file, the records in sub-files.
The single-text suite (`test_bugfixer_fsm.py`) stays green on its own fixtures and cannot show any of
this — that is the trap this file exists to cover.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

import bugfixer_helpers as helpers

_GATE = helpers.HOOKS / "bugfixer_gate.py"
_STATE = helpers.HOOKS / "bugfixer_gate_state.py"

#: The main task: four parts and nothing else. No `### H`, no `### F` — that is the shape under test.
MAIN = (
    "## Task\n\n"
    "The cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n\n"
    "FAILING TEST: pytest tests/test_service.py -> 1 failed\n"
    "BASELINE: 1/2, red: tests/test_service.py\n\n"
    "## Clarifications\n"
    "Q: On which input does it reproduce?  A: overwrite then read\n"
    "Q: What is correct behaviour?  A: read returns the new value\n"
    "Q: Which test proves it?  A: test_service.py\n\n"
    "## Subtasks\n\n"
    "| # | Subtask | File | Status |\n"
    "|---|---|---|---|\n"
    "| ST-1 | route the stale read | [`ST-1.md`](TASK-700/ST-1.md) | {st1} |\n"
    "| ST-2 | probe the second caller | [`ST-2.md`](TASK-700/ST-2.md) | {st2} |\n"
)

#: `H0` and its route record, in the sub-file that owns them.
SUB_1 = (
    "### F2 — route\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | route |\n| Scope | task |\n| Responds to | F1 |\n| Supersedes | — |\n"
    "| Iteration | 1 |\n| Outcome | ROUTED |\n\n"
    "### H0 — the cache key omits the writer\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | 1 |\n| Status | derived |\n| Proposed | F2 |\n| Origin | description |\n"
    "| Mechanism | writer B overwrites key A |\n"
    "| Prediction | isolating keys removes both symptoms |\n"
    "| Discriminator | — |\n\n"
    "#### Records\n- F2 → PROPOSED\n\n"
    "Working on: H0\n"
)

#: The proof of H0, every marker `PROVEN` reads, in the same sub-file.
PROBE_FACTS = (
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_service | stale | hits | 7 | 0 | 0 | fixed |\n"
    "\n"
    "FAILING TEST: pytest tests/test_service.py -> failed\n"
    "FAILING TEST: pytest tests/test_service_dup.py -> failed\n"
    "ФАКТ (RED): pytest -> 2 failed\n"
    "ФАКТ (логи): writer B no longer touches key A\n"
    "Bug: stable\n"
    "Attempt 1 consumed\n"
    "Secrets scan: clean\n"
    "ФАКТ (GREEN): pytest -> 2 passed\n"
)

#: `F1` — the baseline record. It lives in the main task, because phase 1 writes there.
BASELINE_RECORD = (
    "### F1 — baseline\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | research |\n| Scope | task |\n| Responds to | — |\n| Supersedes | — |\n"
    "| Iteration | 1 |\n| Outcome | BASELINE recorded |\n"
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
    return _load("bugfixer_gate_split", _GATE)


@pytest.fixture(scope="module")
def state():
    """The state-machine module under test."""
    return _load("bugfixer_gate_state_split", _STATE)


def _ledger(
    root: Path,
    *,
    st1: str = "⬜ open",
    st2: str = "⬜ open",
    sub1: str | None = SUB_1,
    sub2: str | None = None,
    extra_main: str = "",
) -> Path:
    """Write a split ledger: four parts in the main file, records in sub-files.

    Args:
        root: Temporary directory.
        st1: Status cell of `ST-1`.
        st2: Status cell of `ST-2`.
        sub1: Contents of `ST-1.md`, or ``None`` for no file.
        sub2: Contents of `ST-2.md`, or ``None`` for no file.
        extra_main: Appended to the main file.

    Returns:
        The main task path.
    """
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700.md"
    ledger.write_text(MAIN.format(st1=st1, st2=st2) + extra_main, encoding="utf-8")
    subs = folder / "TASK-700"
    if sub1 is not None or sub2 is not None:
        subs.mkdir(exist_ok=True)
    if sub1 is not None:
        (subs / "ST-1.md").write_text(sub1, encoding="utf-8")
    if sub2 is not None:
        (subs / "ST-2.md").write_text(sub2, encoding="utf-8")
    return ledger


# --- Task 1: the loader and the reader adapter -------------------------------


def test_a_hypothesis_in_a_sub_file_is_parsed(gate, tmp_path: Path) -> None:
    """The reader must see `### H0` that lives in `ST-1.md`, not in the ledger."""
    ledger = _ledger(tmp_path)
    texts = gate.ledger_texts(ledger)
    assert list(gate.parse_hypotheses(texts)) == ["H0"]


def test_the_active_subtask_is_the_first_open_row(gate, tmp_path: Path) -> None:
    """`Working on:` is per run: the table decides which sub-file is live."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="⬜ open")
    texts = gate.ledger_texts(ledger)
    assert texts.active == "ST-2"


def test_an_all_closed_table_produces_no_active_subtask(gate, tmp_path: Path) -> None:
    """A finished task is readable. Refusing to build its texts would crash the gate on `DONE`."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="⏭ skipped — not needed")
    texts = gate.ledger_texts(ledger)
    assert texts.active == ""
    assert texts.all_closed is True
    with pytest.raises(gate.NoOpenSubtaskError):
        texts.require_active()


def test_a_ledger_without_sub_files_is_read_as_one_text(gate, tmp_path: Path) -> None:
    """The 133 inline ledgers keep working: no migration, same reader."""
    ledger = tmp_path / "TASK-701.md"
    ledger.write_text(MAIN.format(st1="✅", st2="✅") + SUB_1, encoding="utf-8")
    texts = gate.ledger_texts(ledger)
    assert texts.is_split is False
    assert list(gate.parse_hypotheses(texts)) == ["H0"]


def test_findings_and_handoffs_are_not_record_files(gate, tmp_path: Path) -> None:
    """`findings/` and `handoff-*.md` reuse `### F1 —`; reading them would fuse three records."""
    ledger = _ledger(tmp_path, sub1=SUB_1)
    folder = tmp_path / "tasks" / "TASK-700"
    (folder / "findings").mkdir()
    (folder / "findings" / "journal.md").write_text("### F1 — a different F1\n", encoding="utf-8")
    (folder / "handoff-2026-11-30-x.md").write_text("### F9 — a note\n", encoding="utf-8")
    ids = [record.id for record in gate.parse_records(gate.ledger_texts(ledger))]
    assert ids == ["F2"]


def test_an_inline_string_is_still_accepted(gate) -> None:
    """The tests written before the split pass a `str`; a second parser would drift from this one."""
    assert list(gate.parse_hypotheses(SUB_1)) == ["H0"]


# --- Task 2: records in table order, numbers continuous ----------------------


def test_records_come_in_table_order_not_file_name_order(gate, tmp_path: Path) -> None:
    """`ФАКТ (GREEN):` is compared by position, so the order must be the work's, not the alphabet's."""
    ledger = _ledger(
        tmp_path,
        st1="✅ done",
        st2="⬜ open",
        sub1=BASELINE_RECORD,
        sub2="### F3 — probe\n| Field | Value |\n|---|---|\n| Kind | probe |\n| Outcome | CONFIRMED |\n",
    )
    # The table names ST-1 first, so F1 precedes F3 even though ST-1 sorts before ST-2 anyway.
    ids = [record.id for record in gate.parse_records(gate.ledger_texts(ledger))]
    assert ids == ["F1", "F3"]


def test_a_duplicate_f_number_is_refused_naming_both_files(gate, tmp_path: Path) -> None:
    """`F2` may not mean two things: `Responds to | F2` would point at the wrong block."""
    ledger = _ledger(
        tmp_path,
        sub1=SUB_1,
        sub2="### F2 — another F2\n| Field | Value |\n|---|---|\n| Kind | research |\n",
    )
    problems = gate.numbering_problems(gate.ledger_texts(ledger))
    assert problems, "a duplicate record number must be refused"
    assert "F2" in problems[0]
    assert "ST-1.md" in problems[0] and "ST-2.md" in problems[0]


def test_a_gap_in_hypothesis_numbers_is_refused(gate, tmp_path: Path) -> None:
    """A gap means a block was deleted, and a deleted hypothesis is a hidden refutation."""
    with_gap = SUB_1 + (
        "\n### H2 — the second caller shares a key\n"
        "| Field | Value |\n|---|---|\n"
        "| Rank | 2 |\n| Status | derived |\n| Proposed | F2 |\n| Origin | logs+search |\n"
        "| Mechanism | m |\n| Prediction | p |\n| Discriminator | d |\n\n"
        "#### Records\n- F2 → PROPOSED\n"
    )
    ledger = _ledger(tmp_path, sub1=with_gap, extra_main=BASELINE_RECORD)
    problems = gate.numbering_problems(gate.ledger_texts(ledger))
    # The reader names the first missing number, not the highest present one.
    assert problems and "`H1` is missing" in problems[0]
