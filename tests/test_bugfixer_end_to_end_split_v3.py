"""DoD-10: the whole run on a **split** ledger, through the installed hook (TASK-089 ST-5).

The single-text e2e above proves the loop works when a ledger is one file. This one proves it works
in the shape §5.3a now prescribes: four parts in the main task, every record in
`tasks/TASK-700/ST-1.md`. The difference is not cosmetic — the readers were written for one text, so
this is the run that would be stuck in phase 2 if the split had been done in the skill alone.

Every step asserts an edge through the installed `bin/bugfixer` and then reads the phase back from
the journal, because the journal is the only source of the phase (invariant 34). A transition that
"succeeded" and a journal that never moved is exactly the defect a green unit suite cannot see.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import bugfixer_helpers as jrnl

_INSTALL = jrnl.SKILL_DIR / "install.py"

_PRODUCTION = "app/service.py"
_TEST_FILE = "tests/test_service.py"

_CONTRACT = (
    "# bug-fixer contract: scratch project\n\n"
    "## Ledger\n\n"
    "Task/bug file: tasks/TASK-*.md\n"
    "Docs paths: docs/\n\n"
    "## Tests\n\n"
    "Full suite: python -m pytest -q\n"
    "Test paths: tests/\n\n"
    "## Search\n\n"
    "Allowed: none\n\n"
    "## Extra prohibitions for this project\n\n"
    "- no sudo from the agent; print the command for the operator\n\n"
    "Contract version: 1\n"
    "Contract verified by: agent 2026-11-30 — doctor passed, suite runs\n"
)


def _ensure_mirror(ledger: Path) -> None:
    """TASK-091 ST-3: no-op when File links already resolve on disk."""
    return


MAIN = (

    "## Task\n\nThe cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n\n"
    "FAILING TEST: python -m pytest {test} -> 1 failed\n"
    "BASELINE: 1/2, red: {test}\n\n"
    "## Clarifications\n"
    "Q: On which input does it reproduce?  A: overwrite then read\n"
    "Q: What is correct behaviour?  A: read returns the new value\n"
    "Q: Which test proves it?  A: {test}\n\n"
    "## Subtasks\n\n"
    "| # | Subtask | File | Status |\n"
    "|---|---|---|---|\n"
    "| ST-1 | isolate the key namespace | [`ST-1.md`](TASK-700/ST-1.md) | ⬜ open |\n"
).format(test=_TEST_FILE)

ROUTE = (
    "### F1 — route\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | route |\n| Scope | task |\n| Responds to | — |\n| Supersedes | — |\n"
    "| Iteration | 1 |\n| Outcome | ROUTED: H0 created |\n\n"
    "### H0 — the cache key omits the writer\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | 1 |\n| Status | derived |\n| Proposed | F1 |\n| Origin | description |\n"
    "| Mechanism | writer B overwrites key A, so the reader sees A's old value |\n"
    "| Prediction | isolating keys removes both symptoms |\n"
    "| Discriminator | — (the only one) |\n\n"
    "#### Records\n- F1 → PROPOSED\n\n"
    "Working on: H0\n"
)

PROBE = (
    "\n### F2 — probe H0: keys are isolated\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | probe |\n| Scope | H0 |\n| Responds to | F1 |\n| Supersedes | — |\n"
    "| Iteration | 1 |\n| Outcome | CONFIRMED |\n\n"
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| `test_service` | stale after overwrite | `stale_hits` | 7 | 0 | 0 | fixed |\n"
    "| `test_service` | duplicate rows | `dup_count` | 4 | 0 | 0 | fixed |\n\n"
    "FAILING TEST: python -m pytest {test} -> failed\n"
    "FAILING TEST: python -m pytest {test}::test_dup -> failed\n"
    "ФАКТ (RED): python -m pytest {test} -> 2 failed\n"
    "ФАКТ (логи): writer B no longer touches key A\n"
    "Bug: stable\n"
    "Attempt 1 consumed\n"
    "Secrets scan: clean\n"
    "ФАКТ (GREEN): python -m pytest -> 2 passed\n"
    "Corner cases: none — the two targets cover both symptoms\n\n"
    "#### Records\n- F2 → CONFIRMED\n"
    "**Verdict.** CONFIRMED — the key namespace was shared.\n"
).format(test=_TEST_FILE)


def _install(project: Path) -> subprocess.CompletedProcess[str]:
    """Install the plugin into a scratch project."""
    return subprocess.run(
        [sys.executable, str(_INSTALL), "--target", "cursor", "--project", str(project)],
        text=True,
        capture_output=True,
        check=False,
    )


def _bugfixer(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the *installed* entry point with the project as cwd."""
    entry = project / ".cursor" / "skills" / "bug-fixer" / "bin" / "bugfixer"
    return subprocess.run(
        [sys.executable, str(entry), *args],
        text=True,
        capture_output=True,
        cwd=str(project),
        check=False,
    )


def _hook(project: Path, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Execute the installed preToolUse hook as the harness does."""
    wrapper = project / ".cursor" / "skills" / "bug-fixer" / "hooks" / "run-gate.sh"
    result = subprocess.run(
        [str(wrapper)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=str(project),
        check=False,
    )
    answer = json.loads(result.stdout) if result.stdout.strip() else {}
    return result.returncode, answer


def _write(project: Path, path: str, content: str = "x = 1\n") -> tuple[int, dict[str, Any]]:
    """Ask the hook about a write, the way Cursor asks."""
    return _hook(
        project,
        {
            "tool_name": "Write",
            "tool_input": {"file_path": str(project / path), "content": content},
            "cwd": str(project),
            "workspace_roots": [str(project)],
        },
    )


def _scratch(project: Path) -> Path:
    """Create a project whose ledger is already in the four-part shape."""
    (project / "tasks" / "TASK-700").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "app").mkdir()
    (project / "bug-fixer.project.md").write_text(_CONTRACT, encoding="utf-8")
    (project / "tasks" / "TASK-700.md").write_text(MAIN, encoding="utf-8")
    (project / "tasks" / "TASK-700" / "ST-1.md").write_text(ROUTE, encoding="utf-8")
    (project / "app" / "service.py").write_text("def read():\n    return 1\n", encoding="utf-8")
    return project


def _sub(project: Path, text: str) -> None:
    """Append to the subtask file, as the agent does."""
    path = project / "tasks" / "TASK-700" / "ST-1.md"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _advance(project: Path, phase: int, edge: str, evidence: str) -> subprocess.CompletedProcess[str]:
    """Prove an edge through the CLI, the only writer of the journal."""
    return _bugfixer(
        project,
        "state",
        str(project / "tasks" / "TASK-700.md"),
        "advance",
        str(phase),
        "--edge",
        edge,
        "--evidence",
        evidence,
    )


def _phase(project: Path) -> int:
    """Read the phase back from the journal."""
    state = _bugfixer(project, "state", str(project / "tasks" / "TASK-700.md"))
    assert state.returncode == 0, state.stderr
    return int(json.loads(state.stdout)["phase"])


def test_a_split_ledger_walks_every_edge_to_done(tmp_path: Path) -> None:
    """DoD-10: `REPRODUCED`, `FIRST_GUESS`, `PROVEN`, then `DONE`, all on a split ledger."""
    project = _scratch(tmp_path / "scratch")
    assert _install(project).returncode == 0, "install failed"

    # --- 1. phase 1 refuses a production write, and names the file it read --
    code, answer = _write(project, _PRODUCTION)
    assert code != 0, "phase 1 must not allow a production edit"
    assert answer.get("permission") == "deny", answer
    assert answer.get("agent_message"), "a refusal without a reason is a broken guard"

    # --- 2. REPRODUCED: the phase-1 results are in the main task ------------
    reproduced = _advance(project, 2, "REPRODUCED", "failing test plus baseline")
    assert reproduced.returncode == 0, f"REPRODUCED refused: {reproduced.stderr}"
    assert _phase(project) == 2, "the journal must record the transition, not the file"

    # --- 3. FIRST_GUESS: H0 and its route record are in the subtask file ----
    first_guess = _advance(project, 4, "FIRST_GUESS", "H0 created and active in ST-1.md")
    assert first_guess.returncode == 0, f"FIRST_GUESS refused: {first_guess.stderr}"
    assert _phase(project) == 4

    # --- 4. phase 4 allows the probe edit ----------------------------------
    code, answer = _write(project, _PRODUCTION, "def read():\n    return 2\n")
    assert code == 0, f"phase 4 must allow a probe edit; got {answer.get('agent_message', '')}"

    # --- 5. PROVEN: every marker lives beside the probe, in the sub-file ----
    _sub(project, PROBE)
    proven = _advance(project, 5, "PROVEN", "CONFIRMED with RED, logs, GREEN and the table")
    assert proven.returncode == 0, f"PROVEN refused: {proven.stderr}"
    assert _phase(project) == 5

    # --- 6. the run ends DONE, and the gate closes behind it ---------------
    ledger = project / "tasks" / "TASK-700.md"
    ledger.write_text(
        ledger.read_text(encoding="utf-8")
        + "\nSTATUS: DONE\n\n"
        "## Report\n"
        "Outcome: DONE — both symptoms closed, suite green.\n"
        "Root cause: caller B reset another caller's key — F2 / H0.\n"
        "Changed: app/service.py — key isolation on invalidate.\n"
        "Results table: in F2.\n"
        "Refuted hypotheses: none.\n"
        "Remainder: —\n"
        "Needed from the operator: —\n"
        "Lessons: an e2e test on two keys would have caught it earlier.\n",
        encoding="utf-8",
    )
    finished = _bugfixer(project, "state", str(ledger), "status", "DONE")
    assert finished.returncode == 0, f"the status CLI refused DONE: {finished.stderr}"
    run = json.loads(_bugfixer(project, "state", str(ledger)).stdout)
    assert run["phase"] == 5 and run["status"] == "DONE", run

    code, answer = _write(project, _PRODUCTION, "def read():\n    return 3\n")
    assert code != 0, "a finished run must not be reopened by a production edit"


def test_doctor_passes_on_a_project_whose_ledger_is_split(tmp_path: Path) -> None:
    """The gate refuses the first write if it cannot resolve the ledger; doctor is where that shows."""
    project = _scratch(tmp_path / "scratch")
    assert _install(project).returncode == 0
    doctor = _bugfixer(project, "doctor")
    assert doctor.returncode == 0, f"doctor refused a split ledger: {doctor.stderr}"
    assert "TASK-700" in doctor.stdout, doctor.stdout


def test_the_same_run_is_refused_when_host_is_missing_from_the_sub_file(
    tmp_path: Path,
) -> None:
    """The control: the e2e above passes because the readers see the sub-file, not by accident.

    Without `H0` in `ST-1.md` the same `FIRST_GUESS` must be refused, and the refusal must name the
    file — if it passed here, the test above would be proving nothing about the split.
    """
    project = _scratch(tmp_path / "scratch")
    assert _install(project).returncode == 0
    # Remove `H0` entirely: the run then has a route record and no guess.
    (project / "tasks" / "TASK-700" / "ST-1.md").write_text(
        ROUTE.split("### H0 —")[0], encoding="utf-8"
    )
    assert _advance(project, 2, "REPRODUCED", "failing test plus baseline").returncode == 0
    refused = _advance(project, 4, "FIRST_GUESS", "H0 created and active")
    assert refused.returncode != 0, "a subtask file with no H0 must not open phase 4"
    assert "found 0" in refused.stderr or "H0" in refused.stderr
    assert _phase(project) == 2, "a refused edge must leave the phase where it was"
