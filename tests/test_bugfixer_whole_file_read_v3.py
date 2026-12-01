"""TASK-091 ST-4: whole-file Read of a large file is refused."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_GATE = jrnl.HOOKS / "bugfixer_gate.py"


def _load():
    spec = importlib.util.spec_from_file_location("bugfixer_gate_whole_file", _GATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_whole_file_read_of_large_file_is_refused_naming_bugfixer_read(tmp_path: Path) -> None:
    """A Read without offset/limit of a file over WHOLE_FILE_LINE_CAP is denied."""
    gate = _load()
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp_path / "T.md"
    ledger.write_text(
        "STATUS: RUNNING\n\n## Task\nx\n\nPhase gate: on\n", encoding="utf-8"
    )
    big = tmp_path / "big.py"
    big.write_text("\n".join(f"line_{i} = {i}" for i in range(gate.WHOLE_FILE_LINE_CAP + 5)) + "\n")
    verdict = gate.decide(
        ledger=ledger,
        tool="read",
        args={"path": str(big)},
    )
    assert not verdict.allow
    assert verdict.verdict_of == "whole-file-read"
    assert "bugfixer read" in verdict.reason


def test_ranged_read_of_large_file_is_allowed(tmp_path: Path) -> None:
    """offset/limit keeps a large-file Read open."""
    gate = _load()
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp_path / "T.md"
    ledger.write_text("STATUS: RUNNING\n\n## Task\nx\n", encoding="utf-8")
    big = tmp_path / "big.py"
    big.write_text("\n".join(f"line_{i} = {i}" for i in range(gate.WHOLE_FILE_LINE_CAP + 5)) + "\n")
    verdict = gate.decide(
        ledger=ledger,
        tool="read",
        args={"path": str(big), "offset": 1, "limit": 20},
    )
    assert verdict.allow, verdict.reason


def test_small_whole_file_read_is_allowed(tmp_path: Path) -> None:
    """Files at or under the cap may still be read whole."""
    gate = _load()
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp_path / "T.md"
    ledger.write_text("STATUS: RUNNING\n\n## Task\nx\n", encoding="utf-8")
    small = tmp_path / "small.py"
    small.write_text("x = 1\n")
    verdict = gate.decide(
        ledger=ledger,
        tool="read",
        args={"path": str(small)},
    )
    assert verdict.allow, verdict.reason


def test_whole_file_read_skips_non_file_and_empty_path(tmp_path: Path) -> None:
    """Missing path / empty path are not whole-file refusals."""
    gate = _load()
    ledger = tmp_path / "TASK.md"
    ledger.write_text("STATUS: RUNNING\nPhase gate: off\n", encoding="utf-8")
    assert gate._whole_file_read_problem("Read", {}, ledger) is None
    assert gate._whole_file_read_problem("Read", {"path": ""}, ledger) is None
    assert (
        gate._whole_file_read_problem("Read", {"path": str(tmp_path / "no-such.py")}, ledger)
        is None
    )


def test_quoted_refusal_passthrough_without_registered_quote() -> None:
    """Unknown verdict_of leaves the reason unchanged."""
    gate = _load()
    reason = "plain refusal text"
    assert gate._quoted_refusal(reason, verdict_of="not-a-real-verdict") == reason

