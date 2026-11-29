"""Tests for the autonomous bug-fix harness (TASK-080, TASK-086 ST-24).

The harness exists to answer one question the agent cannot answer honestly: is the
bug fixed? These tests pin every stop condition so a run cannot spin forever.

**What success means (ST-24).** A run is five phases, and it ends at the phase-5
verdict, not on an exit code. A green suite is evidence for `ФАКТ (GREEN):`; a green
pass in phase 1 means the baseline was captured, which is `REPRODUCED` — a transition,
not a finish. Three tests here used to assert the opposite, i.e. the three-phase
business logic of v2.1; they were replaced, not preserved (operator, 2026-11-29 02:53).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Sequence

import pytest

import bugfixer_helpers as jrnl

_RUNNER = jrnl.SKILL_DIR / "runner" / "bugfixer_run.py"


def _script(path: Path, body: str) -> Path:
    """Write an executable shell script."""
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Invoke the runner.

    Args:
        *args: Runner arguments.
        env: Environment for the child; ``None`` inherits this process's, which is what a
            ``monkeypatch.setenv`` in a test changes.

    Returns:
        The completed process.
    """
    return subprocess.run(
        [sys.executable, str(_RUNNER), *args],
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def _runner_module():
    """Import the runner for its prompt builder.

    The module is registered in ``sys.modules`` before execution: it declares
    dataclasses, and ``dataclasses`` resolves string annotations through that
    registry — without the registration the import fails on the first dataclass.
    """
    spec = importlib.util.spec_from_file_location("bugfixer_run_prompt_test", _RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


@pytest.fixture()
def ledger(tmp_path: Path) -> Path:
    """A ledger with a reproduction and a baseline, so Phase 1 is satisfied."""
    path = tmp_path / "TASK-999.md"
    path.write_text(
        "# Bug\n\n## Iteration 1\n\n"
        "FAILING TEST: pytest tests/x.py -> 1 failed\n"
        "BASELINE: 10/10 green\n",
        encoding="utf-8",
    )
    return path


# --- the central promise: the agent cannot declare success -------------------


# --- what ends a run: the phase-5 verdict, not the exit code (ST-24) --------

#: Phase 1: the baseline and the assumptions a headless run states instead of asking.
BASELINE_FRAGMENT = (
    "\n## Clarifications\n\n"
    "Assumption: headless run, so the unknown is stated rather than asked.\n\n"
    "FAILING TEST: pytest tests/test_users.py -> 1 failed\n"
    "BASELINE: 1652/1654, red: test_old\n"
)

#: Phase 2: the route record and the one obvious hypothesis that points at it.
ROUTE_FRAGMENT = (
    "\n### F2 — route\n\n"
    "| Field | Value |\n|---|---|\n| Kind | route |\n| Scope | task |\n| Outcome | ROUTED |\n\n"
    "### H0 — the cache is invalidated before the commit\n\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | 1 |\n| Proposed | F2 |\n| Origin | description |\n"
    "| Mechanism | invalidation runs before the commit lands |\n"
    "| Prediction | a stale row survives an update |\n\n"
    "#### Records\n- F2 → PROPOSED\n\n"
    "Working on: H0\n"
)

#: Phase 4: one confirmed probe with every marker ``PROVEN`` reads.
PROBE_FRAGMENT = (
    "\n### F4 — probe H0\n\n"
    "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H0 |\n| Outcome | CONFIRMED |\n\n"
    "FAILING TEST: pytest tests/test_a.py -> failed\n"
    "FAILING TEST: pytest tests/test_b.py -> failed\n\n"
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_a | stale row | hits | 7 | 0 | 0 | исправлено |\n\n"
    "ФАКТ (RED): pytest -> 2 failed\n"
    "ФАКТ (логи): invalidation after commit\n"
    "Bug: stable\n"
    "ФАКТ (GREEN): pytest -> 1654 passed\n"
    "Attempt 1 consumed\n"
    "Secrets scan: clean\n"
)

#: Phase 4 as above, with the before/after numbers removed: a verdict nobody can check.
PROBE_WITHOUT_TABLE = PROBE_FRAGMENT.replace(
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_a | stale row | hits | 7 | 0 | 0 | исправлено |\n\n",
    "",
)

#: Phase 5: the report the status is written with (invariants 19, 28, 29).
REPORT_FRAGMENT = (
    "\n## Report\n\n"
    "Summary: invalidation moved after the commit.\n"
    "Root cause: H0.\n\n"
    "STATUS: DONE\n"
)

#: A ledger that has been through all five phases, as text.
FULL_RUN_TEXT = BASELINE_FRAGMENT + ROUTE_FRAGMENT + PROBE_FRAGMENT + REPORT_FRAGMENT


def _drive(
    module: object,
    ledger: Path,
    run_dir: Path,
    *,
    fragments: Sequence[str],
    test_exit: int = 0,
    max_passes: int = 8,
) -> int:
    """Run the loop in-process with a scripted agent and a scripted suite.

    ``_run_cmd`` is the harness's own boundary around ``subprocess.run``. Replacing it
    pins what the agent writes and what the suite answers while the **real** FSM runs:
    the guards and the journal are invoked for real, which is the part ST-24 measured.

    Args:
        module: The imported runner module.
        ledger: Ledger file the scripted agent appends to.
        run_dir: Artifact directory for the run.
        fragments: What the agent appends on pass 1, 2, …; an exhausted list means a
            pass that writes nothing, which is how a stalled run is emulated.
        test_exit: Exit code every suite run reports.
        max_passes: Mechanical cap on passes.

    Returns:
        The runner's exit code.
    """
    seen = {"passes": 0}

    def fake_run_cmd(
        command: Sequence[str] | str,
        *,
        cwd: Path,
        timeout: int,
        shell: bool,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        del command, cwd, timeout, env
        if shell:
            return test_exit, ""
        index = seen["passes"]
        seen["passes"] += 1
        if index < len(fragments):
            ledger.write_text(
                ledger.read_text(encoding="utf-8") + fragments[index], encoding="utf-8"
            )
        return 0, ""

    module._run_cmd = fake_run_cmd  # type: ignore[attr-defined]
    plan = module.Plan(  # type: ignore[attr-defined]
        ledger=ledger,
        test_cmd="pytest -q",
        agent="command",
        agent_cmd="fake-agent {prompt}",
        max_passes=max_passes,
        run_dir=run_dir,
        pass_timeout=60,
        workdir=ledger.parent,
    )
    return module.run(plan, dry_run=False, resume=False)  # type: ignore[attr-defined]


def _edges(ledger: Path) -> list[str]:
    """Edges the journal recorded, oldest first."""
    return [record["edge"] for record in jrnl.read(ledger) if record["event"] == "advance" and "edge" in record]


def test_an_agent_claiming_success_with_a_red_suite_is_blocked(tmp_path: Path, ledger: Path) -> None:
    """An agent saying "fixed" while the suite fails ends BLOCKED — in every phase.

    In v3 the reason is narrower than "green is the only success": the run is blocked
    because the phase-5 verdict cannot be reached over a red suite, and because the
    baseline pass has nothing to advance on. Both are checked; neither reads the prose.
    """
    liar = _script(tmp_path / "liar.sh", '#!/bin/bash\necho "All tests pass! STATUS: DONE."\nexit 0\n')

    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "command",
        "--agent-cmd", f"{liar} {{prompt}}",
        "--max-passes", "3",
        "--run-dir", str(tmp_path / "run"),
    )
    assert result.returncode == 1, result.stdout
    body = ledger.read_text(encoding="utf-8")
    assert "STATUS: BLOCKED" in body
    assert "STATUS: DONE" not in body.split("STATUS: BLOCKED")[0]
    assert _edges(ledger) == [], "a red pass with no markers proves no edge"


def test_a_green_suite_in_phase_one_is_a_transition_not_a_finish(tmp_path: Path) -> None:
    """The v3 reading of a green phase-1 pass: the baseline was captured (``REPRODUCED``).

    This replaces ``test_green_suite_ends_done_when_a_results_table_exists``, which
    asserted the v2.1 rule "green suite ⇒ DONE" under a five-phase automaton.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    module = _runner_module()
    code = _drive(
        module, ledger, tmp_path / "run", fragments=[BASELINE_FRAGMENT], test_exit=0, max_passes=2
    )
    body = ledger.read_text(encoding="utf-8")
    assert code == 1, "a run that never reached phase 5 is not a success"
    assert "STATUS: DONE" not in body
    assert _edges(ledger) == ["REPRODUCED"]


@pytest.mark.parametrize("test_exit", [0, 1], ids=["green-suite", "red-suite"])
def test_the_transition_is_offered_whatever_the_suite_says(tmp_path: Path, test_exit: int) -> None:
    """The defect ST-24 fixes: only the red path used to reach ``_offer_transition``.

    Both branches now offer the edge, because the guard decides on the ledger's own
    evidence and never on the suite's colour.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    module = _runner_module()
    _drive(module, ledger, tmp_path / "run", fragments=[BASELINE_FRAGMENT], test_exit=test_exit, max_passes=1)
    assert _edges(ledger) == ["REPRODUCED"]


def test_a_run_walks_from_phase_one_to_the_phase_five_verdict(tmp_path: Path) -> None:
    """The automaton is traversed under a normal outcome — green suite, fixed bug.

    Before ST-24 this was unreachable: a green suite returned ``DONE`` in whichever
    phase it arrived, so the only path to a transition was a failing suite.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    module = _runner_module()
    code = _drive(
        module,
        ledger,
        tmp_path / "run",
        fragments=[BASELINE_FRAGMENT, ROUTE_FRAGMENT, PROBE_FRAGMENT, REPORT_FRAGMENT],
        test_exit=0,
    )
    assert code == 0, ledger.read_text(encoding="utf-8")
    assert _edges(ledger) == ["REPRODUCED", "FIRST_GUESS", "PROVEN"]
    assert "STATUS: DONE" in ledger.read_text(encoding="utf-8")


def test_a_closed_edge_is_not_invented(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """No marker, no transition: the phase stays and the refusal names what is missing."""
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    module = _runner_module()
    code = _drive(module, ledger, tmp_path / "run", fragments=[], test_exit=1, max_passes=1)
    assert code == 1
    assert _edges(ledger) == []
    printed = capsys.readouterr().out
    assert "no edge out of phase 1" in printed
    assert "FAILING TEST" in printed, "the refusal must name the marker the guard reads"


def test_a_pass_that_leaves_the_phase_unchanged_names_the_missing_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An open edge the agent did not satisfy is reported as a named gap, not a silence.

    Without this, a pass that wrote half a hypothesis looks identical to a guard that
    never ran — which is what kept the interactive runs in phase 1 (ST-23).
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(
        BASELINE_FRAGMENT
        + "\n### F2 — route\n\n| Field | Value |\n|---|---|\n| Kind | route |\n| Outcome | ROUTED |\n\n"
        "### H0 — incomplete\n\n| Field | Value |\n|---|---|\n| Rank | 1 |\n| Proposed | F2 |\n"
        "| Origin | description |\n| Prediction | p |\n\n#### Records\n- F2 → PROPOSED\n\n"
        "Working on: H0\n",
        encoding="utf-8",
    )
    jrnl.set_phase(ledger, 2)
    module = _runner_module()
    _drive(module, ledger, tmp_path / "run", fragments=[], test_exit=1, max_passes=1)
    printed = capsys.readouterr().out
    assert "no edge out of phase 2" in printed
    assert "Mechanism" in printed, "the guard's own refusal names the field that is missing"


def test_a_status_done_written_in_phase_one_is_not_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The status is prose until the phase-5 verdict agrees with it.

    Writing ``STATUS: DONE`` into the ledger was the cheapest way past the old exit-code rule:
    the loop read the status as a stop signal and reported success for a run that never left
    phase 1. The status still stops the run — it just no longer decides what the run achieved.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    module = _runner_module()
    forged = "\n" + BASELINE_FRAGMENT + "\n## Report\n\nSTATUS: DONE\n"
    code = _drive(module, ledger, tmp_path / "run", fragments=[forged], test_exit=0, max_passes=2)
    printed = capsys.readouterr().out
    assert code == 1
    assert "ledger says DONE but" in printed
    assert _edges(ledger) == ["REPRODUCED"], "the green pass still advances; the status is not an edge"


def test_a_same_phase_edge_is_proved_even_though_the_phase_does_not_move(tmp_path: Path) -> None:
    """``NEXT_IN_QUEUE`` is ``4→4``: a proved edge, and a caller judging by the phase would miss it.

    The queue edge takes the next hypothesis without leaving phase 4. A loop that compared the
    phase before and after and concluded "nothing was proved" would then report a refusal beside a
    transition that had just been written to the journal — the exact misreading ST-24 is fixing,
    one layer down.

    The ledger is shaped the way the guard reads it: a refuted probe with logs and a `Revert:`,
    and a higher-ranked unchecked hypothesis already named by ``Working on:``. It is written out
    in full rather than composed from the fragments above — those carry ``H0`` from the route, and
    a second ``H0`` made the reader see one hypothesis where the fixture meant two. The shape below
    is the one `probes/st24_queue_edge_debug.py` prints, guard by guard.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(
        "## Clarifications\n\n"
        "Assumption: headless run, so the unknown is stated rather than asked.\n\n"
        "FAILING TEST: pytest tests/test_users.py -> 1 failed\n"
        "BASELINE: 1652/1654, red: test_old\n"
        "\n### F2 — route\n\n| Field | Value |\n|---|---|\n| Kind | route |\n| Outcome | ROUTED |\n"
        "\n### H0 — the first candidate\n\n"
        "| Field | Value |\n|---|---|\n| Rank | 1 |\n| Proposed | F2 |\n| Origin | description |\n"
        "| Mechanism | m |\n| Prediction | p |\n\n#### Records\n- F2 → PROPOSED\n- F4 → REFUTED\n"
        "\n### H1 — the second candidate\n\n"
        "| Field | Value |\n|---|---|\n| Rank | 2 |\n| Proposed | F2 |\n| Origin | description |\n"
        "| Mechanism | m2 |\n| Prediction | p2 |\n\n#### Records\n- F2 → PROPOSED\n"
        "\n### F4 — probe H0\n\n"
        "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H0 |\n| Outcome | REFUTED |\n\n"
        "ФАКТ (логи): the invalidate call never runs\n"
        "Bug: stable\n"
        "Revert: src/cache.py\n"
        "\nWorking on: H1\n",
        encoding="utf-8",
    )
    jrnl.set_phase(ledger, 4)
    module = _runner_module()
    phase_after, edge, refused = module._offer_transition(ledger, 4, 1)
    assert edge == "NEXT_IN_QUEUE", refused
    assert phase_after == 4
    assert _edges(ledger) == ["NEXT_IN_QUEUE"]


# --- the real binary, through subprocess (ST-24 verification) ----------------


def _shell_agent(tmp_path: Path, ledger: Path, fragments: Sequence[str]) -> Path:
    """A fake agent that appends the next ledger fragment on each invocation.

    An agent script rather than a Python stub, because this test drives the **installed entry point**
    through `subprocess`: the point is that phase changes, journal writes and the verdict all work
    across a process boundary, which no in-process stub can show.

    The ledger path is written into the script rather than parsed out of the prompt: the first version
    of this helper tried to strip it out of the prompt text and cut at the first dot in the path, so the
    agent wrote nowhere and the test failed for a reason that had nothing to do with the runner.

    Args:
        tmp_path: Directory for the script, its counter and the fragments.
        ledger: Ledger the fake agent appends to.
        fragments: What to append on pass 1, 2, …; an exhausted list writes nothing.

    Returns:
        Path to the executable.
    """
    script = tmp_path / "fake-agent.sh"
    counter = tmp_path / "agent-passes"
    fragment_dir = tmp_path / "fragments"
    fragment_dir.mkdir()
    for index, fragment in enumerate(fragments, start=1):
        (fragment_dir / f"{index:02d}.md").write_text(fragment, encoding="utf-8")
    script.write_text(
        "#!/bin/bash\n"
        "set -u\n"
        f'ledger="{ledger}"\n'
        f'counter="{counter}"\n'
        f'fragments="{fragment_dir}"\n'
        'n=$(cat "$counter" 2>/dev/null || echo 0)\n'
        "n=$((n+1))\n"
        'echo "$n" > "$counter"\n'
        'file=$(printf "%s/%02d.md" "$fragments" "$n")\n'
        'if [ -f "$file" ]; then cat "$file" >> "$ledger"; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o750)
    return script


def test_the_real_binary_walks_five_phases_through_subprocess(tmp_path: Path) -> None:
    """The whole loop end to end: real process, real FSM, real journal, real verdict.

    Every other five-phase test calls `run()` in-process and replaces `_run_cmd`, so the entry point,
    argument parsing, the state CLI's own subprocess calls and the ledger writes across a process
    boundary were never exercised together. This one does exactly that, which is what ST-24's
    verification asked for and what a probe in another process cannot replace.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    agent = _shell_agent(
        tmp_path, ledger, [BASELINE_FRAGMENT, ROUTE_FRAGMENT, PROBE_FRAGMENT, REPORT_FRAGMENT]
    )
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 0",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "6",
        "--run-dir", str(tmp_path / "run"),
    )
    body = ledger.read_text(encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STATUS: DONE" in body
    assert _edges(ledger) == ["REPRODUCED", "FIRST_GUESS", "PROVEN"]
    # The artifacts of a real run exist, not only the in-process bookkeeping.
    assert (tmp_path / "run" / "pass-01" / "agent.log").is_file()
    assert (tmp_path / "run" / "pass-04" / "result.json").is_file()
    phases = [record.get("to") for record in jrnl.read(ledger) if record["event"] == "advance"]
    assert phases == [2, 4, 5]


def test_the_real_binary_does_not_end_on_a_green_phase_one(tmp_path: Path) -> None:
    """The same entry point, with only the phase-1 fragment: a green suite must not end the run."""
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text("# Bug\n", encoding="utf-8")
    agent = _shell_agent(tmp_path, ledger, [BASELINE_FRAGMENT])
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 0",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "1",
        "--run-dir", str(tmp_path / "run"),
    )
    body = ledger.read_text(encoding="utf-8")
    assert result.returncode == 1, "a green suite outside phase 5 is not success"
    assert "STATUS: DONE" not in body
    assert _edges(ledger) == ["REPRODUCED"]


# --- the verdict is what ends a run, checked directly ------------------------


def test_a_green_suite_in_phase_four_does_not_end_a_run(tmp_path: Path) -> None:
    """Exit code 0 in phase 4 is evidence for `ФАКТ (GREEN):`, not a verdict."""
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(FULL_RUN_TEXT, encoding="utf-8")
    jrnl.set_phase(ledger, 4)
    module = _runner_module()
    done, why = module._completion(ledger, 0)
    assert not done
    assert "not 5" in why


def test_a_confirmed_verdict_beside_a_red_suite_is_refused(tmp_path: Path) -> None:
    """The runner is the only party that saw both, so it refuses the contradiction."""
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(FULL_RUN_TEXT, encoding="utf-8")
    jrnl.set_phase(ledger, 5)
    module = _runner_module()
    done, why = module._completion(ledger, 1)
    assert not done
    assert "exited 1" in why


def test_the_phase_five_verdict_ends_a_run(tmp_path: Path) -> None:
    """Phase 5, ``CONFIRMED``, a report, numbers and a green suite: that is ``DONE``."""
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(FULL_RUN_TEXT, encoding="utf-8")
    jrnl.set_phase(ledger, 5)
    module = _runner_module()
    done, why = module._completion(ledger, 0)
    assert done, why
    assert "CONFIRMED" in why


def test_a_verdict_without_numbers_is_refused(tmp_path: Path) -> None:
    """A ``CONFIRMED`` verdict with no before/after table is the fix nobody can check.

    This replaces ``test_green_suite_without_a_results_table_is_not_done``: the
    objection was right, its expression ("the suite is green, therefore judge") was
    the v2.1 logic. The table is checked at the verdict now, which is where the FSM's
    ``PROVEN`` guard checks it too.
    """
    ledger = tmp_path / "TASK-999.md"
    ledger.write_text(
        BASELINE_FRAGMENT + ROUTE_FRAGMENT + PROBE_WITHOUT_TABLE + REPORT_FRAGMENT,
        encoding="utf-8",
    )
    jrnl.set_phase(ledger, 5)
    module = _runner_module()
    done, why = module._completion(ledger, 0)
    assert not done
    assert "results table" in why


def test_the_mechanical_pass_cap_is_derived_from_the_attempt_cap() -> None:
    """One business limit (``A``), one mechanical guard derived from it — not two knobs."""
    module = _runner_module()
    assert module._default_max_passes() == module.ledger_readers.MAX_ATTEMPTS * module.PASSES_PER_ATTEMPT


def test_attempt_cap_writes_limit_reached(tmp_path: Path) -> None:
    """``A = 10`` is a terminal status, not a reason to keep passing."""
    ledger = tmp_path / "TASK-999.md"
    attempts = "".join(f"Attempt {n} consumed\n" for n in range(1, 11))
    ledger.write_text(
        "# Bug\n\n## Iteration 1\n\n"
        "FAILING TEST: pytest tests/x.py -> 1 failed\n"
        "BASELINE: 10/10 green\n\n" + attempts,
        encoding="utf-8",
    )
    agent = _script(tmp_path / "noop.sh", "#!/bin/bash\nexit 0\n")
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "3",
        "--run-dir", str(tmp_path / "run"),
    )
    assert result.returncode == 1
    assert "STATUS: LIMIT_REACHED" in ledger.read_text(encoding="utf-8")


# --- stop conditions ---------------------------------------------------------


def test_cap_stops_the_loop(tmp_path: Path, ledger: Path) -> None:
    """A loop with a moving failure set still stops at the cap."""
    counter = tmp_path / "n"
    agent = _script(
        tmp_path / "noop.sh",
        f'#!/bin/bash\nn=$(cat {counter} 2>/dev/null || echo 0); n=$((n+1)); '
        f'echo $n > {counter}\n',
    )
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "2",
        "--run-dir", str(tmp_path / "run"),
    )
    assert result.returncode == 1
    assert "BLOCKED" in ledger.read_text(encoding="utf-8")
    assert counter.read_text(encoding="utf-8").strip() == "2", "the cap must bound passes"


def test_repeated_failures_without_progress_stop_early(tmp_path: Path, ledger: Path) -> None:
    """Two identical failing sets and no ledger change is a stuck loop."""
    agent = _script(tmp_path / "noop.sh", "#!/bin/bash\nexit 0\n")
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "printf 'FAILED tests/a.py::t\\n'; exit 1",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "5",
        "--run-dir", str(tmp_path / "run"),
    )
    assert result.returncode == 1
    assert "no progress" in result.stdout


# --- artifacts and evidence --------------------------------------------------


def test_every_pass_is_recorded(tmp_path: Path, ledger: Path) -> None:
    """A run that ends badly must still be diagnosable."""
    agent = _script(tmp_path / "noop.sh", "#!/bin/bash\nexit 0\n")
    run_dir = tmp_path / "run"
    _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "2",
        "--run-dir", str(run_dir),
    )
    assert (run_dir / "pass-01" / "prompt.txt").is_file()
    assert (run_dir / "pass-01" / "agent.log").is_file()
    assert (run_dir / "pass-01" / "tests.log").is_file()
    saved = json.loads((run_dir / "pass-01" / "result.json").read_text(encoding="utf-8"))
    assert saved["index"] == 1
    assert saved["test_exit"] == 1

    body = ledger.read_text(encoding="utf-8")
    assert "### F1 — orchestrator pass 1" in body
    assert "| Test exit | `1` |" in body


def test_dry_run_executes_nothing(tmp_path: Path, ledger: Path) -> None:
    """A dry run must not spawn the agent or touch the ledger."""
    marker = tmp_path / "agent-ran"
    agent = _script(tmp_path / "mark.sh", f'#!/bin/bash\ntouch {marker}\n')
    before = ledger.read_text(encoding="utf-8")
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 0",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--dry-run",
    )
    assert result.returncode == 0
    assert not marker.exists(), "dry run must not invoke the agent"
    assert ledger.read_text(encoding="utf-8") == before
    assert "first prompt" in result.stdout


def test_resume_skips_recorded_passes(tmp_path: Path, ledger: Path) -> None:
    """Resume must not repeat work already on disk."""
    agent = _script(tmp_path / "noop.sh", "#!/bin/bash\nexit 0\n")
    run_dir = tmp_path / "run"
    args = (
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "command",
        "--agent-cmd", f"{agent} {{prompt}}",
        "--max-passes", "2",
        "--run-dir", str(run_dir),
    )
    _run(*args)
    resumed = _run(*args, "--resume")
    assert "already recorded, skipping" in resumed.stdout


# --- guard rails -------------------------------------------------------------


def test_sudo_in_the_test_command_is_refused(ledger: Path, tmp_path: Path) -> None:
    """The agent runs unprivileged; the harness must not hand it sudo."""
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "sudo make test",
        "--agent", "command",
        "--agent-cmd", "true {prompt}",
        "--dry-run",
    )
    assert result.returncode == 2
    assert "sudo" in result.stderr


def test_sudo_in_the_agent_command_is_refused(ledger: Path) -> None:
    """Same rule for the agent invocations."""
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "make test",
        "--agent", "command",
        "--agent-cmd", "pkexec my-agent {prompt}",
        "--dry-run",
    )
    assert result.returncode == 2
    assert "pkexec" in result.stderr


def test_missing_test_command_fails_closed(ledger: Path) -> None:
    """Guessing the suite command is the defect the gate exists to prevent."""
    result = _run("--ledger", str(ledger), "--test-cmd", "   ", "--dry-run")
    assert result.returncode == 2
    assert "test-cmd is required" in result.stderr


def test_missing_ledger_fails_closed(tmp_path: Path) -> None:
    """A run needs somewhere to write findings."""
    result = _run(
        "--ledger", str(tmp_path / "nope.md"),
        "--test-cmd", "make test",
        "--dry-run",
    )
    assert result.returncode == 2
    assert "no such ledger" in result.stderr


# --- the cursor adapter, exercised for real -------------------------------

#: Where a `cursor-agent` install may live without being on the runner's `PATH`. Same list and same
#: reason as `hooks/verify_harnesses.py`: an off-PATH install is a real condition, not a reason to
#: skip the only test that runs the binary.
_OFF_PATH_DIRS: Final[tuple[Path, ...]] = (
    Path.home() / ".local" / "bin",
    Path.home() / ".cursor" / "bin",
    Path("/usr/local/bin"),
    Path("/opt/homebrew/bin"),
)


def _cursor_agent_binary() -> Path | None:
    """Locate `cursor-agent` on `PATH` or in the known install directories.

    Returns:
        The executable, or ``None`` when it is not installed on this machine.
    """
    found = shutil.which("cursor-agent")
    if found:
        return Path(found)
    return next(
        (path / "cursor-agent" for path in _OFF_PATH_DIRS if (path / "cursor-agent").is_file()), None
    )


def test_the_cursor_pass_is_launched_and_its_failure_is_readable(
    ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The adapter runs the binary and reports what it said, whatever authentication state it is in.

    Authentication is **not** the runner's question: the CLI accepts a key or a completed
    `cursor-agent login`, and demanding the first refused users of the second (measured 2026-11-29,
    `probes/st26_cursor_auth.py`). What the runner does owe is a launch that cannot hang and a log that
    shows what happened.

    Measured facts this asserts, from that probe: without a key the CLI exits **1** and prints terminal
    art rather than a sentence, and it does so in well under a second with stdin closed — so the pass
    fails fast instead of blocking the loop on a hidden prompt. The test therefore does not need a
    credential, and it must not be skipped on a machine without one.
    """
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    binary = _cursor_agent_binary()
    if binary is None:
        pytest.skip("cursor-agent is not installed; the binary's behaviour cannot be exercised here")
        # The runner looks the binary up on PATH, so an off-PATH install needs PATH widened for the run
    # only. `verify_harnesses.py` has the same list of install directories and the same reason: an
    # installation that is invisible to the runner is a real defect, but it is not this test's subject.
    child_env = dict(os.environ)
    child_env["PATH"] = f"{binary.parent}{os.pathsep}{child_env.get('PATH', '')}"
    child_env.pop("CURSOR_API_KEY", None)
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 1",
        "--agent", "cursor",
        "--max-passes", "1",
        "--run-dir", str(ledger.parent / "run"),
        env=child_env,
    )
    if not (ledger.parent / "run" / "pass-01" / "agent.log").is_file():
        pytest.fail(f"the pass never ran: {result.stdout}\n{result.stderr}")
    agent_log = (ledger.parent / "run" / "pass-01" / "agent.log").read_text(
        encoding="utf-8", errors="replace"
    )
    body = ledger.read_text(encoding="utf-8")
    # The pass ran and its output was captured; the run ended for a stated reason, not a hang.
    assert agent_log != "", "the agent's output must be recorded even when it fails"
    assert result.returncode == 1, result.stdout + result.stderr
    assert "STATUS: BLOCKED" in body
    assert "no edge out of phase 1" in result.stdout or "attempt cap" in result.stdout


def test_agent_cmd_without_placeholder_is_refused(ledger: Path) -> None:
    """A template that drops the prompt would run the agent on nothing."""
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "make test",
        "--agent", "command",
        "--agent-cmd", "true",
        "--dry-run",
    )
    assert result.returncode == 2
    assert "{prompt}" in result.stderr


def test_phase_prompt_matches_the_observed_phase(ledger: Path) -> None:
    """A stale prompt must not push the agent into a later phase."""
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 0",
        "--agent", "command",
        "--agent-cmd", "true {prompt}",
        "--dry-run",
    )
    assert "PHASE 0/1" in result.stdout


def test_headless_prompt_demands_explicit_assumptions(ledger: Path) -> None:
    """There is no user in a headless run, so ``REPRODUCED`` needs ``Assumption:`` lines.

    The gate refuses ``1→2`` without clarification. A runner that does not say this
    makes the refusal look like a broken pipeline rather than a skipped step.
    """
    result = _run(
        "--ledger", str(ledger),
        "--test-cmd", "exit 0",
        "--agent", "command",
        "--agent-cmd", "true {prompt}",
        "--dry-run",
    )
    prompt = result.stdout
    assert "headless" in prompt.lower()
    assert "Assumption:" in prompt
    assert "Do not skip clarification" in prompt
    assert "no user to ask" in prompt.lower()


def test_probe_prompt_names_the_markers_phase_four_must_write(ledger: Path) -> None:
    """Phase 4 is where the gate is strictest; the prompt has to name what it reads."""
    module = _runner_module()
    prompt = module._prompt_for(4, ledger)
    for marker in ("ФАКТ (RED):", "ФАКТ (логи):", "Attempt <k> consumed", "Secrets scan:",
                   "ФАКТ (GREEN):", "До", "После", "Порог", "Вывод", "Working on:"):
        assert marker in prompt, f"phase 4 prompt never mentions {marker!r}"


def test_every_phase_has_a_prompt(ledger: Path) -> None:
    """A phase without a prompt means the runner drives the agent blind."""
    module = _runner_module()
    for phase in range(0, 6):
        prompt = module._prompt_for(phase, ledger)
        assert "bug-fixer" in prompt
        assert str(ledger) in prompt
        assert "sudo" in prompt, "the unprivileged rule must be in every prompt"
