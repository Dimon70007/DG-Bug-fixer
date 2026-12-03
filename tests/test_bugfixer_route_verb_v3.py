"""`bugfixer state <ledger> route` — the two answers phase 2 needs, without reading a sub-file.

The operator's point of 2026-11-30 04:39: *«мы пытались оставить в фазе2 чтение только основного файла задачи, но
из-за "Фазе 2 нужен счётчик попыток там, где он потрачен" у нас происходит чтение всех подзадач, хотя реально
нужен только счетчик, может нам стоит как то вынести счетчик или автоматизировать при помощи скрипта?»*

He is right, and the code says so: `guard_already_tried` reads exactly two things — `attempt_count` and
`verdict_of_last_probe` — and both are computed by the gate over the whole run already. So phase 2 does not need
the sub-files' *text*; it needs two numbers, and a number is not a read.

What this verb must not do, all of it measured for the analogous `read` verb:

* print a number it did not compute from the ledger — a reset without the operator's authorisation is a refusal
  (`-1`), not a count;
* hide a refusal: an unreadable sub-file, an all-closed table and two `🔄` rows are refusals;
* round the ambiguity away: "no attempt" and "cannot tell" are different answers.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Final

import bugfixer_helpers as helpers

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
ENTRY: Final[Path] = ROOT / "bin" / "bugfixer"
GATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate.py"
STATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate_state.py"

MAIN: Final[str] = (
    "# TASK-700 — the route answers\n\n"
    "## Task\n\nThe cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n\nFAILING TEST: pytest tests/test_a.py -> 1 failed\n\n"
    "## Subtasks\n\n| # | Subtask | File | Status |\n|---|---|---|---|\n"
    "| ST-1 | route the read | [`ST-1.md`](TASK-700/ST-1.md) | {st1} |\n"
    "| ST-2 | probe the caller | [`ST-2.md`](TASK-700/ST-2.md) | {st2} |\n\n"
    "## Report\n\n_Written when the run ends._\n"
)

PROBE: Final[str] = (
    "# {subtask} — {title}\n\n"
    "### F{n} — probe of the shared key namespace\n"
    "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H{n} |\n| Outcome | {outcome} |\n\n"
    "ФАКТ (логи): the mechanism is absent on this path.\n"
    "Bug: stable\n"
    "Attempt {n} consumed\n\n"
    "## Working notes\nProse a phase-2 read never needs.\n"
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
    sub1: str | None = None,
    sub2: str | None = None,
    phase: int = 2,
) -> Path:
    """Write a two-subtask ledger in the four-part shape.

    ``phase`` defaults to 2: that is where ``FIRST_GUESS`` / ``ALREADY_TRIED`` are legal
    (TASK-098 ST-3 / CR-28 — route must not propose an edge the current phase rejects).
    """
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700-route.md"
    ledger.write_text(MAIN.format(st1=st1, st2=st2), encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    (subs / "ST-1.md").write_text(
        sub1
        if sub1 is not None
        else PROBE.format(subtask="ST-1", title="route", n=1, outcome="REFUTED"),
        encoding="utf-8",
    )
    (subs / "ST-2.md").write_text(
        sub2
        if sub2 is not None
        else PROBE.format(subtask="ST-2", title="probe", n=2, outcome="REFUTED"),
        encoding="utf-8",
    )
    helpers.set_phase(ledger, phase)
    return ledger


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the entry point."""
    return subprocess.run(
        [sys.executable, str(ENTRY), *args], text=True, capture_output=True, check=False
    )


def test_the_route_verb_prints_the_attempt_count_and_the_last_verdict(tmp_path: Path) -> None:
    """The two answers `ALREADY_TRIED` needs, and nothing to read them from."""
    ledger = _ledger(tmp_path)
    result = _cli("state", str(ledger), "route")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["attempts"] == 2
    assert payload["last_verdict"] == "REFUTED"
    assert "edge" in payload, "the verb must say which exit the history decides, or the agent decides again"
    assert "Prose a phase-2 read never needs" not in result.stdout


def test_the_route_verb_decides_the_edge_the_same_way_the_gate_does(tmp_path: Path) -> None:
    """The control ST-6 was written for: the cheap answer and the expensive one must agree."""
    ledger = _ledger(tmp_path)
    gate = _load("bugfixer_gate_route", GATE)
    state = _load("bugfixer_state_route", STATE)
    texts = gate.ledger_texts(ledger)
    refusal = state.guard_already_tried(texts, {})
    payload = json.loads(_cli("state", str(ledger), "route").stdout)
    assert payload["attempts"] == state.attempt_count(texts)
    assert payload["last_verdict"] == state.verdict_of_last_probe(texts)
    assert (refusal is None) == (payload["edge"] == "ALREADY_TRIED")


def test_no_attempt_yet_is_first_guess_and_not_zero_attempts_of_nothing(tmp_path: Path) -> None:
    """`FIRST_GUESS` and `ALREADY_TRIED` are different edges, and zero attempts is the first."""
    ledger = _ledger(
        tmp_path,
        sub1="# ST-1 — route\n\n### F1 — route\n| Field | Value |\n|---|---|\n| Kind | route |\n",
        sub2="# ST-2 — probe\n\n### F2 — research\n| Field | Value |\n|---|---|\n| Kind | research |\n",
    )
    payload = json.loads(_cli("state", str(ledger), "route").stdout)
    assert payload["attempts"] == 0
    assert payload["edge"] == "FIRST_GUESS"


def test_a_confirmed_last_probe_says_proven_and_not_research(tmp_path: Path) -> None:
    """A solved task must not be routed back into research."""
    ledger = _ledger(
        tmp_path,
        sub2=PROBE.format(subtask="ST-2", title="probe", n=2, outcome="CONFIRMED"),
        phase=4,
    )
    payload = json.loads(_cli("state", str(ledger), "route").stdout)
    assert payload["last_verdict"] == "CONFIRMED"
    assert payload["edge"] == "PROVEN"


def test_an_unauthorized_reset_is_a_refusal_not_a_count(tmp_path: Path) -> None:
    """A reset the operator did not authorise makes the cap decorative; the verb must not print a number."""
    ledger = _ledger(tmp_path)
    ledger.write_text(
        ledger.read_text(encoding="utf-8") + "\nCounter reset: A -> 0\n", encoding="utf-8"
    )
    result = _cli("state", str(ledger), "route")
    assert result.returncode == 2
    assert "Counter reset" in result.stderr
    assert result.stdout == ""


def test_an_unreadable_sub_file_is_a_refusal(tmp_path: Path) -> None:
    """The count cannot be trusted if a file it counts could not be read."""
    ledger = _ledger(tmp_path)
    sub1 = tmp_path / "tasks" / "TASK-700" / "ST-1.md"
    os.chmod(sub1, 0o000)
    try:
        result = _cli("state", str(ledger), "route")
    finally:
        os.chmod(sub1, 0o600)
    assert result.returncode == 2
    assert "ST-1.md" in result.stderr


def test_two_in_work_rows_are_a_refusal(tmp_path: Path) -> None:
    """The table cannot say where the run is, and the route answer would be about the wrong subtask."""
    ledger = _ledger(tmp_path, st1="🔄 in work", st2="🔄 in work")
    result = _cli("state", str(ledger), "route")
    assert result.returncode == 2
    assert "ST-1" in result.stderr and "ST-2" in result.stderr


def test_the_route_verb_does_not_read_the_sub_files_for_prose(tmp_path: Path) -> None:
    """The operator's point, measured on the output: the answer is two numbers, not the history.

    A ledger whose sub-files carry a large body of prose must give the same answer as one that carries none,
    because the answer is a count and a verdict — if the output grew with the prose, phase 2 would still be
    paying for the history it does not use.
    """
    lean = _ledger(tmp_path / "lean")
    fat_prose = "## Working notes\n" + ("A paragraph of reasoning no route needs. " * 200) + "\n"
    fat = _ledger(
        tmp_path / "fat",
        sub1=PROBE.format(subtask="ST-1", title="route", n=1, outcome="REFUTED") + "\n" + fat_prose,
        sub2=PROBE.format(subtask="ST-2", title="probe", n=2, outcome="REFUTED") + "\n" + fat_prose,
    )
    lean_result = _cli("state", str(lean), "route")
    fat_result = _cli("state", str(fat), "route")
    assert lean_result.returncode == 0, lean_result.stderr
    assert fat_result.returncode == 0, fat_result.stderr
    assert lean_result.stdout == fat_result.stdout, (
        "the route answer changed with prose it does not read — it is still reading the history"
    )
