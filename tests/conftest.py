"""Fixtures shared by the gate's test modules.

`gate` and `project` lived in one module and were copied into a second; a third copy was the point at
which they became shared code. The project is a phase-1 run with a contract, a ledger and a journal,
because phase 1 is where every measured refusal happened.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

_HOOKS = jrnl.HOOKS

CONTRACT = (
    "Contract version: 1\n"
    "Contract verified by: agent 2026-11-29 — pytest ran\n\n"
    "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n"
    "## Tests\n\nFull suite: pytest\nTest paths: tests/\n"
    "## Search\n\nSearch: none\n"
    "## Extra prohibitions\n\n- no sudo\n"
)


@pytest.fixture()
def gate():
    """The gate module, imported as the plugin ships it.

    Returns:
        The imported module, so a test exercises shipped code rather than a copy.
    """
    if str(_HOOKS) not in sys.path:
        sys.path.insert(0, str(_HOOKS))
    return importlib.import_module("bugfixer_gate")


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """A project in phase 1 with a contract and a ledger.

    Args:
        tmp_path: The per-test directory.

    Returns:
        The ledger path, which the gate uses to find the project and its phase.
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "logs" / "dumps").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bug-fixer.project.md").write_text(CONTRACT, encoding="utf-8")
    ledger = tmp_path / "tasks" / "TASK-1.md"
    ledger.write_text(
        "## Task\nfix\n\n## Clarifications\nQ: a  A: b\nQ: c  A: d\nQ: e  A: f\n\n"
        "FAILING TEST: pytest -> 1 failed\nBASELINE: 5/5\n",
        encoding="utf-8",
    )
    jrnl.set_phase(ledger, 1)
    return ledger
