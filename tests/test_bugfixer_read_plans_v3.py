"""`bugfixer read <ledger> phase4|phase5` — one subtask for a working read, records for the decision.

ST-7. Two plans, each with the decision it must not change:

* **`phase4`** — the working read is the **active subtask**, the operator's point of 2026-11-30 03:19: *«мы на
  каждом прогоне фазы 4 должны читать вместо всех задач и подзадач только выбранную подзадачу»*. It is not a
  filter but the right file, so the test is that the text it prints carries the active file and none of the
  others' bodies.
* **`phase5`** — every sub-file's **record blocks, whole**. Measured: 77% of the corpus is prose outside a
  record, and `probes/st7_plans_by_phase.py` found **zero** evidence lines outside a record in ten real files —
  so `records+fact` buys nothing and the simpler plan is the one implemented.

Both must refuse where `phase2` refuses: an all-closed table, two `🔄` rows, an unreadable sub-file.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
ENTRY: Final[Path] = ROOT / "bin" / "bugfixer"
GATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate.py"
STATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate_state.py"

MAIN: Final[str] = (
    "# TASK-700 — the plan per phase\n\n"
    "## Task\n\nThe cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n\nFAILING TEST: pytest tests/test_a.py -> 1 failed\n\n"
    "## Subtasks\n\n| # | Subtask | File | Status |\n|---|---|---|---|\n"
    "| ST-1 | route the read | [`ST-1.md`](TASK-700/ST-1.md) | {st1} |\n"
    "| ST-2 | probe the second caller | [`ST-2.md`](TASK-700/ST-2.md) | {st2} |\n\n"
    "## Report\n\n_Written when the run ends._\n"
)

RECORD: Final[str] = (
    "# {subtask} — {title}\n\n"
    "### F{n} — probe of the shared key namespace\n"
    "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H{n} |\n| Outcome | CONFIRMED |\n\n"
    "| Test | What it checks | Metric | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| `test_{n}` | the second writer leaves the key | `duplicates` | 4 | 0 | 0 | fixed |\n\n"
    "ФАКТ (логи): the mechanism is absent on this path.\n"
    "Attempt {n} consumed\n\n"
    "## Working notes — {subtask}\nProse only {subtask} has, which no other plan should show.\n"
)


def _load(name: str, path: Path):
    """Import a module from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _ledger(
    root: Path,
    *,
    st1: str = "🔄 in work",
    st2: str = "⬜ open",
) -> Path:
    """Write a two-subtask ledger in the four-part shape."""
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700-plans.md"
    ledger.write_text(MAIN.format(st1=st1, st2=st2), encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    (subs / "ST-1.md").write_text(
        RECORD.format(subtask="ST-1", title="route", n=1), encoding="utf-8"
    )
    (subs / "ST-2.md").write_text(
        RECORD.format(subtask="ST-2", title="probe", n=2), encoding="utf-8"
    )
    return ledger


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the entry point."""
    return subprocess.run(
        [sys.executable, str(ENTRY), *args], text=True, capture_output=True, check=False
    )


# --- phase4: the working read is one subtask --------------------------------


def test_phase4_prints_the_active_subtask_in_full(tmp_path: Path) -> None:
    """The operator's point: a working read is the chosen subtask, not every subtask."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase4")
    assert result.returncode == 0, result.stderr
    assert "Prose only ST-1 has" in result.stdout, "the active subtask must be read in full, prose included"
    assert "Prose only ST-2 has" not in result.stdout, (
        "another subtask's body was read: that is the whole-file read the plan exists to avoid"
    )


def test_phase4_keeps_the_main_task_whole(tmp_path: Path) -> None:
    """`## Task`, `## Subtasks` and `STATUS:` are level-2 and no plan may drop them."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase4")
    assert "## Task" in result.stdout
    assert "## Subtasks" in result.stdout
    assert "| ST-2 |" in result.stdout, "the table is how a run knows what is left"


def test_phase4_follows_the_marker_and_not_the_file_order(tmp_path: Path) -> None:
    """`🔄` on the second row: the working read is ST-2, whatever the table order."""
    ledger = _ledger(tmp_path, st1="⬜ open", st2="🔄 in work")
    result = _cli("read", str(ledger), "phase4")
    assert result.returncode == 0, result.stderr
    assert "Prose only ST-2 has" in result.stdout
    assert "Prose only ST-1 has" not in result.stdout


def test_phase4_is_cheaper_than_every_subtask(tmp_path: Path) -> None:
    """Measured on the output: fewer characters than the whole file set."""
    ledger = _ledger(tmp_path)
    folder = tmp_path / "tasks" / "TASK-700"
    whole = ledger.read_text(encoding="utf-8") + "".join(
        path.read_text(encoding="utf-8") for path in sorted(folder.glob("ST-*.md"))
    )
    result = _cli("read", str(ledger), "phase4")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) < len(whole)


# --- phase5: records, whole, with their rows --------------------------------


def test_phase5_keeps_the_results_table_rows(tmp_path: Path) -> None:
    """The report quotes numbers, so a plan that dropped table rows would make it unquotable."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "| `test_1` |" in result.stdout, "a results row is part of a record, not prose around it"
    assert "| 4 | 0 | 0 | fixed |" in result.stdout


def test_phase5_drops_the_prose_outside_records(tmp_path: Path) -> None:
    """The saving: a `## Working notes` section is not a record."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "Prose only ST-1 has" not in result.stdout
    assert "Prose only ST-2 has" not in result.stdout


def test_phase5_reads_every_subtask_not_only_the_active_one(tmp_path: Path) -> None:
    """A finished run's evidence lives in every subtask's file, not only the open one."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="🔄 in work")
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "### F1 —" in result.stdout, "ST-1 is closed, and its record still proves the run"
    assert "### F2 —" in result.stdout


def test_phase5_skips_a_subtask_with_no_work(tmp_path: Path) -> None:
    """A queued subtask has no record, so reading it buys nothing — the operator's rule of 04:01."""
    ledger = _ledger(tmp_path)
    folder = tmp_path / "tasks" / "TASK-700"
    (folder / "ST-2.md").write_text(
        "# ST-2 — probe the second caller\n\n## Planned steps\nNothing done here yet.\n",
        encoding="utf-8",
    )
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "Nothing done here yet" not in result.stdout
    assert "### F1 —" in result.stdout, "the sub-file with work must still be read"


def test_phase5_reads_the_active_subtask_even_though_it_is_not_closed(tmp_path: Path) -> None:
    """**The trap.** A closed-only plan drops the `CONFIRMED` probe, which lives in the active sub-file."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="🔄 in work")
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "### F2 —" in result.stdout, "the active sub-file carries the verdict that justifies phase 5"
    assert "| Outcome | CONFIRMED |" in result.stdout
    gate = _load("bugfixer_gate_p5trap", GATE)
    state = _load("bugfixer_state_p5trap", STATE)
    printed = result.stdout
    assert state.verdict_of_last_probe(printed) == "CONFIRMED", (
        "a plan keyed on `closed` reports the previous verdict and refuses a green run"
    )


def test_phase5_reads_a_run_that_finished_on_an_early_subtask(tmp_path: Path) -> None:
    """**The operator's counter-example.** Five subtasks, the cause found on ST-2, the rest `⏭`.

    Such a run reaches phase 5 with **no open row**, so a plan demanding the active subtask refuses exactly the
    run it exists for — and its refusal advises marking a finished row `⬜`. The plan must read instead, and read
    only ST-1 and ST-2.
    """
    folder = tmp_path / "tasks"
    folder.mkdir()
    ledger = folder / "TASK-700-early.md"
    ledger.write_text(
        "# TASK-700 — early finish\n\n## Task\n\nstale cache\n\n## Phase 1 results\n\n"
        "FAILING TEST: pytest -> 1 failed\n\n## Subtasks\n\n"
        "| # | Subtask | File | Status |\n|---|---|---|---|\n"
        "| ST-1 | route the read | [`ST-1.md`](TASK-700/ST-1.md) | ✅ done |\n"
        "| ST-2 | probe the caller | [`ST-2.md`](TASK-700/ST-2.md) | ✅ CONFIRMED |\n"
        "| ST-3 | split the cache | [`ST-3.md`](TASK-700/ST-3.md) | ⏭ ST-2 closed the task |\n"
        "| ST-4 | publish | [`ST-4.md`](TASK-700/ST-4.md) | ⏭ ST-2 closed the task |\n\n"
        "## Report\n\n_Done._\n",
        encoding="utf-8",
    )
    subs = folder / "TASK-700"
    subs.mkdir()
    (subs / "ST-1.md").write_text(RECORD.format(subtask="ST-1", title="route", n=1), encoding="utf-8")
    (subs / "ST-2.md").write_text(RECORD.format(subtask="ST-2", title="probe", n=2), encoding="utf-8")
    for name in ("ST-3", "ST-4"):
        (subs / f"{name}.md").write_text(
            f"# {name} — skipped\n\nNot needed: ST-2 confirmed the cause.\n", encoding="utf-8"
        )

    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "### F1 —" in result.stdout and "### F2 —" in result.stdout
    assert "Not needed: ST-2 confirmed" not in result.stdout, "a skipped subtask has no work to read"

    # And `phase4` still refuses it: a working read with no open row has nothing to work on.
    assert _cli("read", str(ledger), "phase4").returncode == 2


def test_the_plan_descriptions_do_not_trail_the_behaviour(tmp_path: Path) -> None:
    """`--help` is the contract a reader acts on, so it must not be a stale copy of an older plan.

    Written after `phase5` changed twice in one session (skip unworked sub-tasks; then stop refusing a finished
    run) and its help line still said "every sub-file's record blocks". A description that trails the behaviour
    is the second copy this project keeps paying for, so the test reads the description and checks the two
    clauses a reader would rely on.
    """
    bin_path = ROOT / "bin" / "bugfixer"
    source = bin_path.read_text(encoding="utf-8")
    block = source.split("READ_PLANS", 1)[1].split("}", 1)[0]
    assert "has work" in block, "phase5's help must say it reads only sub-tasks that carry work"
    assert "finished run reads rather than refuses" in block, (
        "phase5's help must say a finished run is read, or the operator meets the refusal it no longer raises"
    )
    assert "no table rows" in block, (
        "phase2's help must say it drops table rows, or the difference from phase5 is invisible"
    )
    # And the behaviour those clauses describe is the behaviour the verb has, on one ledger that shows both.
    ledger = _ledger(tmp_path, st1="✅ done", st2="✅ done")
    folder = tmp_path / "tasks" / "TASK-700"
    (folder / "ST-2.md").write_text("# ST-2\n\nNo work done here.\n", encoding="utf-8")
    phase5 = _cli("read", str(ledger), "phase5")
    assert phase5.returncode == 0, "a finished run must read"
    assert "No work done here" not in phase5.stdout, "a sub-file without work must not be read"
    assert "| `test_1` |" in phase5.stdout, "phase5 keeps the table rows the description promises"


def test_phase5_decides_the_same_as_the_whole_text(tmp_path: Path) -> None:
    """The acceptance test: a cheaper read that decides differently is wrong, not cheap."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="🔄 in work")
    gate = _load("bugfixer_gate_p5", GATE)
    state = _load("bugfixer_state_p5", STATE)
    whole = "\n\n".join(fragment.text for fragment in gate.ledger_texts(ledger).texts())
    printed = _cli("read", str(ledger), "phase5").stdout
    assert state.verdict_of_last_probe(printed) == state.verdict_of_last_probe(whole)
    assert state.attempt_count(printed) == state.attempt_count(whole)
    assert state.attempt_count(printed) == 2, "the fixture must carry attempts, or the check is 0 == 0"


def test_phase5_keeps_the_green_run_and_the_regression_order(tmp_path: Path) -> None:
    """`_green_run_problem` compares positions across fragments, so both markers must survive."""
    ledger = _ledger(tmp_path)
    folder = tmp_path / "tasks" / "TASK-700"
    (folder / "ST-2.md").write_text(
        RECORD.format(subtask="ST-2", title="probe", n=2)
        + "\nФАКТ (GREEN): pytest -> 1654 passed\nФАКТ (регрессия): tests/test_old.py -> failed\n",
        encoding="utf-8",
    )
    result = _cli("read", str(ledger), "phase5")
    assert result.returncode == 0, result.stderr
    assert "ФАКТ (GREEN):" in result.stdout
    assert "ФАКТ (регрессия):" in result.stdout
    assert result.stdout.index("ФАКТ (GREEN):") < result.stdout.index("ФАКТ (регрессия):")


# --- the refusals every plan shares ----------------------------------------


def test_an_all_closed_table_is_a_refusal_for_the_plans_that_need_a_subtask(tmp_path: Path) -> None:
    """A finished run is legitimate, and each plan answers it by its own question.

    `phase2` and `phase4` work **on** a subtask, so a table with no open row has nothing for them to work on and
    they refuse. `phase5` reads what **was done**, which is a property of the content — so it prints, and the
    case where it must is a run that closed the rest `⏭` when the cause was found early
    (`test_phase5_reads_a_run_that_finished_on_an_early_subtask`).
    """
    ledger = _ledger(tmp_path, st1="✅ done", st2="✅ done")
    for plan in ("phase2", "phase4"):
        result = _cli("read", str(ledger), plan)
        assert result.returncode == 2, f"{plan} printed a read of a finished task"
        assert result.stdout == "", f"{plan} printed a partial read beside its refusal"
    finished = _cli("read", str(ledger), "phase5")
    assert finished.returncode == 0, (
        "phase5 refused a finished run: it reads what was done, and a finished run is exactly that"
    )
    assert "### F1 —" in finished.stdout and "### F2 —" in finished.stdout


def test_every_plan_refuses_two_in_work_rows(tmp_path: Path) -> None:
    """A pointer that can point twice is not a pointer."""
    ledger = _ledger(tmp_path, st1="🔄 in work", st2="🔄 in work")
    for plan in ("phase4", "phase4"):
        result = _cli("read", str(ledger), plan)
        assert result.returncode == 2
        assert "ST-1" in result.stderr and "ST-2" in result.stderr


def test_every_plan_refuses_an_unreadable_sub_file(tmp_path: Path) -> None:
    """A refusal must name the file, never become an empty print."""
    ledger = _ledger(tmp_path)
    sub1 = tmp_path / "tasks" / "TASK-700" / "ST-1.md"
    for plan in ("phase4", "phase5"):
        os.chmod(sub1, 0o000)
        try:
            result = _cli("read", str(ledger), plan)
        finally:
            os.chmod(sub1, 0o600)
        assert result.returncode == 2, f"{plan} read past an unreadable file"
        assert "ST-1.md" in result.stderr
