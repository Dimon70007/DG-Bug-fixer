"""The gate-side readers a split ledger breaks, and the ones it must not touch (TASK-089 ST-5).

Three readers were not named in the first draft of ST-5 and each breaks differently:

* `is_tooling_ledger` decides what advice a phase-1 refusal gives. A run whose `H0` sits in a
  sub-file is a bug-fix run; calling it `tooling` sends the agent to `Phase gate: off`, the
  documented exit for a task that will never reach phase 4 — reachable, and wrong.
* `counter_problems` validates `Attempt`/`Recheck` numbering. An attempt in a sub-file is the same
  counter, and a run that loses it silently forgets work that was paid for.
* the `CHANGELOG.md` evidence check reads `**Verdict.**` and `ФАКТ (GREEN):`, both of which live
  beside the probe that produced them. Read from the main task alone, the entry can never be written.

Two readers must keep reading one text, and the comments there say why: `task_fingerprint` (the goal
lives in one place) and `secret_problems` (it already scans sub-files, more widely on purpose).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

import bugfixer_helpers as helpers

_GATE = helpers.HOOKS / "bugfixer_gate.py"

MAIN = (
    "## Task\n\n"
    "The cache returns a stale value after an overwrite.\n\n"
    "## Clarifications\n"
    "Q: On which input does it reproduce?  A: overwrite then read\n"
    "Q: What is correct behaviour?  A: read returns the new value\n"
    "Q: Which test proves it?  A: test_service.py\n\n"
    "## Subtasks\n\n"
    "| # | Subtask | File | Status |\n"
    "|---|---|---|---|\n"
    "| ST-1 | probe the stale read | [`ST-1.md`](TASK-700/ST-1.md) | ⬜ open |\n"
)

SUB = (
    "### F2 — route\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | route |\n| Scope | task |\n| Outcome | ROUTED |\n\n"
    "### H0 — the cache key omits the writer\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | 1 |\n| Status | derived |\n| Proposed | F2 |\n| Origin | description |\n"
    "| Mechanism | writer B overwrites key A |\n"
    "| Prediction | isolating keys removes both symptoms |\n"
    "| Discriminator | — |\n\n"
    "#### Records\n- F2 → PROPOSED\n\n"
    "Working on: H0\n"
)

PROBE = (
    "### F3 — probe H0\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | probe |\n| Scope | H0 |\n| Outcome | CONFIRMED |\n\n"
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_service | stale | hits | 7 | 0 | 0 | fixed |\n\n"
    "FAILING TEST: pytest tests/test_service.py -> failed\n"
    "FAILING TEST: pytest tests/test_service_dup.py -> failed\n"
    "ФАКТ (RED): pytest -> 2 failed\n"
    "ФАКТ (логи): writer B no longer touches key A\n"
    "Bug: stable\n"
    "Attempt 1 consumed\n"
    "Secrets scan: clean\n"
    "ФАКТ (GREEN): pytest -> 2 passed\n"
    "**Verdict.** CONFIRMED — the key namespace was shared.\n"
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
    return _load("bugfixer_gate_side", _GATE)


def _split(root: Path, *, sub: str = SUB, main_extra: str = "") -> Path:
    """Write a split ledger: four parts main, records in `ST-1.md`."""
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700.md"
    ledger.write_text(MAIN + main_extra, encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    (subs / "ST-1.md").write_text(sub, encoding="utf-8")
    return ledger


# --- is_tooling_ledger ------------------------------------------------------


def test_a_hypothesis_in_a_sub_file_is_not_a_tooling_ledger(gate, tmp_path: Path) -> None:
    """`H0` in the sub-file is a bug-fix run; `tooling` advice would send it to `Phase gate: off`."""
    ledger = _split(tmp_path)
    assert gate.is_tooling_ledger(gate.ledger_texts(ledger)) is False


def test_a_ledger_with_no_records_anywhere_is_still_tooling(gate, tmp_path: Path) -> None:
    """The distinction must survive the change, or every refusal starts lying in the other way."""
    ledger = _split(tmp_path, sub="Just prose about what this subtask will do.\n")
    assert gate.is_tooling_ledger(gate.ledger_texts(ledger)) is True


# --- counter_problems -------------------------------------------------------


def test_an_attempt_in_a_sub_file_is_counted(gate, tmp_path: Path) -> None:
    """An attempt paid in a sub-file is the same counter; losing it forgets paid work."""
    ledger = _split(tmp_path, sub=SUB + "\n" + PROBE)
    assert gate.count_attempts(gate.ledger_texts(ledger)) == 1
    assert gate.counter_problems(gate.ledger_texts(ledger)) == []


def test_an_attempt_gap_across_files_is_refused(gate, tmp_path: Path) -> None:
    """`Attempt 2` without `Attempt 1` means a line was deleted, wherever the lines live."""
    ledger = _split(tmp_path, sub=SUB + "\n" + PROBE.replace("Attempt 1", "Attempt 3"))
    problems = gate.counter_problems(gate.ledger_texts(ledger))
    assert problems and "gap" in problems[0]


# --- the CHANGELOG evidence check -------------------------------------------


def test_the_verdict_and_the_green_run_are_found_in_the_sub_file(gate, tmp_path: Path) -> None:
    """Both markers live beside the probe; read from the main task alone the entry is never writable."""
    ledger = _split(tmp_path, sub=SUB + "\n" + PROBE)
    (tmp_path / "bug-fixer.project.md").write_text(
        "Coverage command: python3 scripts/cov.py\nMin coverage: 75\n", encoding="utf-8"
    )
    args = {"content": "## Unreleased\n\n- fixed the stale read\n\ntested: 90%\n"}
    problem = gate._changelog_problem(args, ledger)
    assert "**Verdict.**" not in problem, problem
    assert "ФАКТ (GREEN)" not in problem, problem


def test_a_missing_green_run_is_still_refused_with_the_file_named(gate, tmp_path: Path) -> None:
    """The check must still bite, and say which file it read."""
    ledger = _split(tmp_path, sub=SUB + "\n" + PROBE.replace("ФАКТ (GREEN)", "ФАКТ (RED)2"))
    args = {"content": "## Unreleased\n\n- fixed the stale read\n\ntested: 90%\n"}
    problem = gate._changelog_problem(args, ledger)
    assert problem
    assert "ST-1.md" in problem


# --- the readers that must not change -------------------------------------


def test_the_task_fingerprint_reads_the_main_task_only(gate, tmp_path: Path) -> None:
    """The goal lives in one place; a sub-file that mentions `## Task` must not move it."""
    ledger = _split(tmp_path, sub=SUB + "\n## Task\nsomething else entirely\n")
    texts = gate.ledger_texts(ledger)
    assert gate.task_fingerprint(texts) == gate.task_fingerprint(texts.main.text)
