"""OpenCode V2 bootstrap: a broken guard must not lock the agent out of fixing it.

The gate's own `fail-closed` verdict means "the gate cannot decide because its state is
broken" — an unverified contract, an unreadable ledger, an internal error. Those are setup
problems, not tool violations. The V2 plugin lets them through with a one-time warning while
still throwing on every real refusal.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_GATE = jrnl.HOOKS / "bugfixer_gate.py"
_V2 = jrnl.HOOKS / "opencode" / "index.ts"


def _run(payload: dict[str, object], ledger: Path) -> subprocess.CompletedProcess[str]:
    """Run the gate the way the V2 plugin does."""
    return subprocess.run(
        [sys.executable, str(_GATE), "--ledger", str(ledger)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )


def _code_lines(text: str) -> str:
    """Strip comments so a check inspects code, not prose."""
    without_block = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return "\n".join(
        line for line in without_block.splitlines() if not line.strip().startswith("//")
    )


def _block(text: str, start: str) -> str:
    """The brace-delimited block that follows a marker."""
    tail = text.split(start, 1)[1]
    return tail.split("}", 1)[0]


# --- the gate exposes the verdict id ------------------------------------------


def test_gate_marks_a_setup_failure_with_the_fail_closed_verdict(project: Path) -> None:
    """A host can tell 'contract not ready' from 'phase ban' without parsing English."""
    # An unreadable payload is the gate's own setup error, not a tool rule.
    result = subprocess.run(
        [sys.executable, str(_GATE), "--ledger", str(project)],
        input="{not json",
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["permission"] == "deny"
    assert payload["verdict"] == "fail-closed", payload


def test_gate_still_reports_a_real_refusal_verdict(project: Path) -> None:
    """The new field must not erase the rule id of an ordinary refusal."""
    result = _run({"tool_name": "Write", "tool_input": {"file_path": "/outside-a/x"}}, project)
    assert result.returncode == 2, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["verdict"] == "outside-project", payload


# --- the V2 plugin fails open only for setup ----------------------------------


def test_missing_gate_does_not_throw() -> None:
    """The exact failure that locked the agent out in TASK-093."""
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    block = _block(code, "if (!existsSync(gate))")
    assert "noteSetupProblem(" in block
    assert "throw" not in block


def test_spawn_error_allows_and_marks_setup_error() -> None:
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    block = _block(code, 'child.on("error"')
    assert "allow: true" in block
    assert "setupError: true" in block
    assert "allow: false" not in block


def test_fail_closed_verdict_is_treated_as_setup_not_refusal() -> None:
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    assert 'const SETUP_VERDICT = "fail-closed"' in code
    block = _block(code, 'if (parsed?.verdict === SETUP_VERDICT)')
    assert "allow: true" in block
    assert "setupError: true" in block


def test_an_unparseable_gate_failure_fails_open() -> None:
    """A crashing gate emits no verdict; that is a broken install, not a deny."""
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    assert 'reason: `bug-fixer gate failed (exit ${code}) without a verdict.`' in code
    assert code.count("setupError: true") >= 3


def test_real_refusals_still_block() -> None:
    """Fail-open must not turn the guard into decoration."""
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    assert "if (!verdict.allow) throw new Error(verdict.reason)" in code
    assert "if (parsed?.agent_message)" in code  # the deny path stays after the setup branch


def test_setup_warning_is_logged_once_per_reason() -> None:
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    assert "new Set<string>()" in code
    assert "if (warnings.has(reason)) return" in code
    assert "console.warn(" in code


def test_unsupported_version_skips_the_hook_without_throwing() -> None:
    code = _code_lines(_V2.read_text(encoding="utf-8"))
    block = code.split("if (compareVersions(version, MIN_VERSION) < 0)", 1)[1].split(
        "const warnings", 1
    )[0]
    assert "console.warn(" in block
    assert "return" in block
    assert "throw" not in block
