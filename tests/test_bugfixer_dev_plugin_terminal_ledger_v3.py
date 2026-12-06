"""TASK-101: `--dev-plugin` is consent, not just a plugin-tree write exemption.

The flag is passed to `decide()` but not to ledger discovery. A project whose active ledger is
terminal therefore fails closed before any tool is classified: the agent may edit the plugin but
cannot read it, run `git`, or create a ledger. These tests drive the real CLI entry point so the
fail-closed path is included, not just the verdict function.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_GATE = Path(__file__).parents[1] / "hooks" / "bugfixer_gate.py"

CONTRACT = (
    "Contract version: 1\n"
    "Contract verified by: agent 2026-12-06 — pytest ran\n\n"
    "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\nRaw dumps: logs/dumps/\n"
    "## Tests\n\nFull suite: pytest\nTest paths: tests/\n"
    "## Search\n\nSearch: none\n"
)


@pytest.fixture()
def terminal_project(tmp_path: Path) -> Path:
    """A project whose explicitly selected ledger is finished."""
    (tmp_path / "tasks").mkdir()
    (tmp_path / "skills" / "bug-fixer").mkdir(parents=True)
    (tmp_path / "bug-fixer.project.md").write_text(CONTRACT, encoding="utf-8")
    done = tmp_path / "tasks" / "TASK-099.md"
    done.write_text("# Finished\nSTATUS: DONE\n", encoding="utf-8")
    selector = tmp_path / ".dg_bug_fixer" / "active-ledger"
    selector.parent.mkdir()
    selector.write_text(f"{done}\n", encoding="utf-8")
    return tmp_path


def _run(project: Path, tool: str, args: dict[str, object], *flags: str) -> subprocess.CompletedProcess[str]:
    payload = json.dumps(
        {"tool_name": tool, "tool_input": args, "cwd": str(project), "workspace_roots": [str(project)]}
    )
    return subprocess.run(
        [sys.executable, str(_GATE), *flags],
        input=payload,
        text=True,
        capture_output=True,
        check=False,
        cwd=str(project),
    )


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("Read", {"file_path": "skills/bug-fixer/SKILL.md"}),
        ("Bash", {"command": "git status"}),
        ("Bash", {"command": "cat tasks/TASK-099.md"}),
    ],
)
def test_dev_plugin_lifts_terminal_ledger_fail_closed(
    terminal_project: Path, tool: str, args: dict[str, object]
) -> None:
    """Without the flag the terminal ledger fails closed; with it the call is classified."""
    without = _run(terminal_project, tool, args)
    assert without.returncode == 2, without.stdout
    assert json.loads(without.stdout)["verdict"] == "fail-closed"
    assert "terminal" in json.loads(without.stdout)["agent_message"]

    with_flag = _run(terminal_project, tool, args, "--dev-plugin")
    assert with_flag.returncode == 0, with_flag.stdout
    assert json.loads(with_flag.stdout)["permission"] == "allow"


@pytest.mark.parametrize("path", ["tasks/TASK-100.md", ".dg_bug_fixer/tasks/TASK-100/main.md"])
def test_dev_plugin_keeps_ledger_creation_open(terminal_project: Path, path: str) -> None:
    """Creating or mirroring a ledger is setup in both modes, not a lockout."""
    args = {"file_path": path, "contents": "# New task\n"}
    without = _run(terminal_project, "Write", args)
    if path.startswith(".dg_bug_fixer/"):
        assert without.returncode == 2  # fail-closed stays intact without the flag
    else:
        assert without.returncode == 0  # creating a task file is setup in both modes
    assert _run(terminal_project, "Write", args, "--dev-plugin").returncode == 0
