"""TASK-091 ST-6: LIMIT_REACHED enters phase 5 (option C).

The cap is a transition, not a special write mode. Writing ``STATUS: LIMIT_REACHED``
appends one journal record with ``status`` and ``to: 5``; phase 5 then allows the
report and refuses code.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

import bugfixer_helpers as jrnl

_GATE = jrnl.HOOKS / "bugfixer_gate.py"


def _load(name: str, path: Path):
    """Import a module from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


@pytest.fixture(scope="module")
def gate():
    """The gate under test."""
    return _load("bugfixer_gate_limit_reached", _GATE)


def _contract(tmp_path: Path) -> None:
    """Minimal project contract so discovery and test paths resolve."""
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")


def _ledger_with_attempts(tmp_path: Path, *, n: int, status: str = "RUNNING") -> Path:
    """A ledger whose attempt counter is ``n``."""
    _contract(tmp_path)
    lines = [
        f"STATUS: {status}",
        "",
        "## Task",
        "cap exit",
        "",
    ]
    for i in range(1, n + 1):
        lines.append(f"Attempt {i} consumed")
    ledger = tmp_path / "TASK-cap.md"
    ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ledger


def test_limit_reached_status_write_advances_to_phase_5_atomically(gate, tmp_path: Path) -> None:
    """At A=10, writing STATUS: LIMIT_REACHED is allowed and records to:5 + status together."""
    ledger = _ledger_with_attempts(tmp_path, n=10)
    jrnl.set_phase(ledger, 4)
    body = ledger.read_text(encoding="utf-8").replace(
        "STATUS: RUNNING", "STATUS: LIMIT_REACHED"
    )
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(ledger), "content": body},
    )
    assert verdict.allow, verdict.reason
    events = jrnl.read(ledger)
    atomic = [
        row
        for row in events
        if row.get("event") == "advance"
        and row.get("to") == 5
        and row.get("status") == "LIMIT_REACHED"
    ]
    assert atomic, events
    assert gate.read_phase(ledger) == 5


def test_report_write_allowed_after_limit_reached_transition(gate, tmp_path: Path) -> None:
    """After the atomic transition, a ## Report write into the ledger is allowed."""
    ledger = _ledger_with_attempts(tmp_path, n=10, status="LIMIT_REACHED")
    jrnl.append(
        ledger,
        event="advance",
        why="cap",
        **{"from": 4, "to": 5, "status": "LIMIT_REACHED"},
    )
    body = ledger.read_text(encoding="utf-8") + "\n## Report\nSummary.\n"
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(ledger), "content": body},
    )
    assert verdict.allow, verdict.reason


def test_code_edit_still_refused_at_limit_reached(gate, tmp_path: Path) -> None:
    """Phase 5 still refuses production code after LIMIT_REACHED."""
    ledger = _ledger_with_attempts(tmp_path, n=10, status="LIMIT_REACHED")
    jrnl.append(
        ledger,
        event="advance",
        why="cap",
        **{"from": 4, "to": 5, "status": "LIMIT_REACHED"},
    )
    (tmp_path / "src").mkdir()
    target = tmp_path / "src" / "a.py"
    target.write_text("x = 1\n", encoding="utf-8")
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(target), "content": "x = 2\n"},
    )
    assert not verdict.allow
    assert verdict.verdict_of in {"phase-ban", "terminal-status"}


def test_report_heading_with_em_dash_qualifier_counts(gate) -> None:
    """CR-33a: ## Report — ST-1, date is a report heading."""
    text = "## Report — ST-1, 2026-11-30\nSummary.\n"
    assert gate._REPORT_RE.search(text) is not None
    assert gate.terminal_status_problems(text, "LIMIT_REACHED") == []


def test_frozen_ledger_is_retired_from_discovery(gate) -> None:
    """CR-33c: a header that begins with frozen retires the ledger."""
    text = "⛔ FROZEN 2026-11-30 by the operator.\n# TASK-090\n"
    assert gate.ledger_is_retired(text) is True
    quoted = "> ⛔ FROZEN 2026-11-30 by the operator.\n# TASK-090\n"
    assert gate.ledger_is_retired(quoted) is True


def test_attempt_cap_allows_limit_reached_transition(gate, tmp_path: Path) -> None:
    """A=10 no longer refuses the STATUS: LIMIT_REACHED write itself."""
    ledger = _ledger_with_attempts(tmp_path, n=10)
    jrnl.set_phase(ledger, 1)
    body = ledger.read_text(encoding="utf-8").replace(
        "STATUS: RUNNING", "STATUS: LIMIT_REACHED"
    )
    verdict = gate.decide(
        ledger=ledger,
        tool="StrReplace",
        args={
            "path": str(ledger),
            "old_string": "STATUS: RUNNING",
            "new_string": "STATUS: LIMIT_REACHED",
        },
    )
    assert verdict.allow, verdict.reason
    assert gate.read_phase(ledger) == 5


def test_torn_limit_reached_status_without_advance_is_repaired(gate, tmp_path: Path) -> None:
    """Crash between status and advance: next write repairs to phase 5."""
    ledger = _ledger_with_attempts(tmp_path, n=10, status="LIMIT_REACHED")
    jrnl.append(ledger, event="status", status="LIMIT_REACHED", why="torn")
    assert gate.read_phase(ledger) == 1
    body = ledger.read_text(encoding="utf-8") + "\n## Report\nSummary.\n"
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(ledger), "content": body},
    )
    assert verdict.allow, verdict.reason
    assert gate.read_phase(ledger) == 5
    events = jrnl.read(ledger)
    assert any(
        row.get("event") == "advance" and row.get("to") == 5 and row.get("status") == "LIMIT_REACHED"
        for row in events
    )


def test_denied_limit_reached_write_leaves_journal_phase_unchanged(
    gate, tmp_path: Path
) -> None:
    """TASK-092 ST-1: a refused LIMIT_REACHED write must not leave to:5 in the journal."""
    ledger = _ledger_with_attempts(tmp_path, n=10)
    jrnl.set_phase(ledger, 4)
    phase_before = gate.read_phase(ledger)
    # Fixture shape matches existing secret-scanner tests (not a live credential).
    body = ledger.read_text(encoding="utf-8").replace(
        "STATUS: RUNNING", "STATUS: LIMIT_REACHED"
    ) + "\ntoken ghp_abcdefghijklmnopqrstuvwx\n"
    verdict = gate.decide(
        ledger=ledger,
        tool="write",
        args={"path": str(ledger), "content": body},
    )
    assert not verdict.allow, "expected secret-in-record (or similar) deny"
    assert gate.read_phase(ledger) == phase_before
    events = jrnl.read(ledger)
    assert not any(
        row.get("event") == "advance"
        and row.get("to") == 5
        and row.get("status") == "LIMIT_REACHED"
        for row in events
    )
