"""Regression tests for active-ledger discovery."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path


def _load_gate(path: Path):
    """Load the gate module from the plugin checkout."""
    spec = importlib.util.spec_from_file_location("bugfixer_active_ledger_gate", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_discovery_ignores_a_newer_completed_bugfix_ledger(tmp_path: Path) -> None:
    """An ordinary task must not inherit an unrelated finished run."""
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n", encoding="utf-8"
    )
    ordinary = tasks / "TASK-094.md"
    completed_bugfix = tasks / "TASK-095-old-bugfix.md"
    ordinary.write_text("# Configuration task\n", encoding="utf-8")
    completed_bugfix.write_text(
        "# Bug\n\nFAILING TEST: pytest tests/x.py -> 1 failed\n\n"
        "STATUS: RUNNING\n\n## Report\n\nDone.\n",
        encoding="utf-8",
    )
    (completed_bugfix.with_name(completed_bugfix.name + ".bugfixer.jsonl")).write_text(
        json.dumps(
            {
                "at": "2026-12-01T00:00:00Z",
                "event": "status",
                "why": "completed",
                "status": "DONE",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(ordinary, (1_600_000_000, 1_600_000_000))
    os.utime(completed_bugfix, (1_700_000_000, 1_700_000_000))

    gate = _load_gate(Path(__file__).parents[1] / "hooks" / "bugfixer_gate.py")

    found = gate.discover_ledger(tmp_path)

    assert found == ordinary.resolve()


def test_nested_hook_cwd_uses_project_root_active_ledger_selector(tmp_path: Path) -> None:
    """A hook started below the project root must still honor its active ledger."""
    tasks = tmp_path / "tasks"
    nested = tmp_path / "packages" / "worker"
    tasks.mkdir()
    nested.mkdir(parents=True)
    (tmp_path / "bug-fixer.project.md").write_text(
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n", encoding="utf-8"
    )
    selected = tasks / "TASK-095.md"
    newer = tasks / "TASK-096.md"
    selected.write_text("# Selected bug\nSTATUS: RUNNING\n", encoding="utf-8")
    newer.write_text("# Newer bug\nSTATUS: RUNNING\n", encoding="utf-8")
    selector = tmp_path / ".dg_bug_fixer" / "active-ledger"
    selector.parent.mkdir()
    selector.write_text(f"{selected}\n", encoding="utf-8")
    os.utime(selected, (1_600_000_000, 1_600_000_000))
    os.utime(newer, (1_700_000_000, 1_700_000_000))

    gate = _load_gate(Path(__file__).parents[1] / "hooks" / "bugfixer_gate.py")

    found = gate._resolve_ledger({"cwd": str(nested)}, None)

    assert found == selected.resolve()
