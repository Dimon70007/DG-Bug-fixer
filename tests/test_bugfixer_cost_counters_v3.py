"""TASK-091 ST-5: cost is measured and reported, never capped."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_STATE = jrnl.HOOKS / "bugfixer_gate_state.py"


def test_cost_reports_counters_without_refusing_on_count(tmp_path: Path) -> None:
    """`bugfixer state <ledger> cost` prints counters; a high deny count is not a refusal."""
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp_path / "T.md"
    ledger.write_text("STATUS: RUNNING\n\n## Task\nx\n", encoding="utf-8")
    for i in range(50):
        jrnl.append(
            ledger,
            event="deny",
            why=f"fixture {i}",
            verdict_of="phase-ban",
            tool="shell",
        )
    result = subprocess.run(
        [sys.executable, str(_STATE), str(ledger), "cost"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["denies"] == 50
    assert payload["denies_by_rule"]["phase-ban"] == 50
    assert "no consumption ceiling" in payload["note"]


def test_high_call_count_does_not_refuse_a_write(tmp_path: Path) -> None:
    """ST-5: nothing refuses a call because of how many calls already happened."""
    import importlib.util

    gate_path = jrnl.HOOKS / "bugfixer_gate.py"
    spec = importlib.util.spec_from_file_location("bugfixer_gate_cost", gate_path)
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)

    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp_path / "T.md"
    ledger.write_text(
        "Phase gate: off\nSTATUS: RUNNING\n\n## Task\nx\n",
        encoding="utf-8",
    )
    for i in range(200):
        jrnl.append(ledger, event="deny", why=f"n{i}", verdict_of="phase-ban", tool="shell")
    target = tmp_path / "notes.md"
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(target), "content": "ok\n"},
    )
    assert verdict.allow, verdict.reason
