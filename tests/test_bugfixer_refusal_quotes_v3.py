"""TASK-091 ST-7: every refusal quotes an invariant sentence from the spec."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_GATE = jrnl.HOOKS / "bugfixer_gate.py"
_SPEC = jrnl.PROJECT_ROOT / "docs" / "bug-fixer-v3-spec.md"


def _load():
    """Load the gate module."""
    spec = importlib.util.spec_from_file_location("bugfixer_gate_quotes", _GATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_every_deny_message_quotes_invariant_sentence_from_spec() -> None:
    """Each RULE_QUOTES sentence is found verbatim in the spec."""
    gate = _load()
    assert _SPEC.is_file(), _SPEC
    spec_text = _SPEC.read_text(encoding="utf-8")
    missing: list[str] = []
    for verdict, (number, sentence, _fix) in gate.RULE_QUOTES.items():
        if sentence not in spec_text:
            missing.append(f"{verdict} (invariant {number}): {sentence!r}")
    assert not missing, "sentences not in docs/bug-fixer-v3-spec.md:\n" + "\n".join(missing)


def test_every_verdict_of_has_an_invariant_quote() -> None:
    """Every known verdict_of in RULE_QUOTES maps to an invariant number."""
    gate = _load()
    required = {
        "phase-ban",
        "inline-script",
        "unknown-tool",
        "unreadable-command",
        "journal-write",
        "terminal-status",
        "terminal-phase",
        "terminal-field",
        "attempt-cap",
        "counter-reset",
        "secret-in-record",
        "outside-project",
        "privilege-escalation",
        "changelog-evidence",
        "table-form",
        "fail-closed",
        "no-ledger",
        "legacy-ledger",
        "unreadable-status",
        "unreadable-payload",
        "whole-file-read",
        "mirrored-user-file",
    }
    missing = sorted(required - set(gate.RULE_QUOTES))
    assert not missing, f"verdicts without RULE_QUOTES: {missing}"


def test_rule_quotes_use_semantically_owned_invariant_numbers() -> None:
    """TASK-092 ST-4: verdict_of maps to the invariant that describes that refuse reason."""
    gate = _load()
    expected_numbers = {
        "outside-project": 43,
        "inline-script": 51,
        "phase-ban": 53,
        "attempt-cap": 3,
        "terminal-status": 54,
        "terminal-phase": 54,
        "terminal-field": 19,
        "secret-in-record": 26,
        "journal-write": 33,
        "privilege-escalation": 55,
        "changelog-evidence": 49,
        "whole-file-read": 56,
        "mirrored-user-file": 57,
    }
    wrong: list[str] = []
    for verdict, number in expected_numbers.items():
        got = gate.RULE_QUOTES[verdict][0]
        if got != number:
            wrong.append(f"{verdict}: expected invariant {number}, got {got}")
    assert not wrong, "semantic ownership broken:\n" + "\n".join(wrong)


def test_deny_appends_rule_and_fix_lines() -> None:
    """_deny wraps the reason with Rule (invariant N) and Fix:."""
    gate = _load()
    verdict = gate._deny("this writes outside the project", verdict_of="outside-project")
    assert not verdict.allow
    assert 'Rule (invariant 43): "Write only inside the open project."' in verdict.reason
    assert verdict.reason.rstrip().endswith(
        "Fix: Keep temporary files inside the project (`logs/` or the contract's Raw dumps)."
    ) or "\nFix:" in verdict.reason
