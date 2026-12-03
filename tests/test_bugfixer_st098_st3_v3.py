"""TASK-098 ST-3: ledger / FSM / contract invariant remediations (CR-28/44/45/46/48/49)."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as helpers

_HOOKS = helpers.HOOKS
_STATE = _HOOKS / "bugfixer_gate_state.py"
_GATE = _HOOKS / "bugfixer_gate.py"
_CONTRACT = helpers.SKILL_DIR / "lib" / "bugfixer" / "contract.py"


def _load(name: str, path: Path):
    """Import a module from a path."""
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


def _run_state(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the state CLI."""
    return subprocess.run(
        [sys.executable, str(_STATE), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def test_route_does_not_propose_an_edge_the_phase_rejects(tmp_path: Path) -> None:
    """CR-28: route must not print FIRST_GUESS when the journal is already in phase 5."""
    ledger = tmp_path / "TASK-098-st3.md"
    ledger.write_text(
        "## Task\n\nFAILING TEST: pytest -> 1 failed\nBASELINE: red\nSTATUS: RUNNING\n",
        encoding="utf-8",
    )
    helpers.set_phase(ledger, 5)
    result = _run_state(str(ledger), "route")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload.get("phase") == 5
    assert payload.get("edge") != "FIRST_GUESS", payload


def test_hypothesis_ready_requires_discriminator_when_two_or_more(tmp_path: Path) -> None:
    """CR-45: with two hypotheses, Discriminator is required (template + HYPOTHESIS_READY)."""
    from test_bugfixer_fsm import AT_PHASE_3

    text = AT_PHASE_3.replace("| Discriminator | отличие |\n", "")
    assert text.count("### H") >= 2
    assert "| Discriminator |" not in text
    ledger = tmp_path / "T.md"
    ledger.write_text(text, encoding="utf-8")
    helpers.set_phase(ledger, 3)
    result = _run_state(str(ledger), "advance", "4", "--evidence", "x")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Discriminator" in result.stderr


def test_unreadable_main_ledger_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """CR-46: an OSError on the main ledger must not become an empty RUNNING run."""
    gate = _load("bugfixer_gate_st098_st3", _GATE)
    ledger = tmp_path / "TASK.md"
    ledger.write_text("STATUS: DONE\n", encoding="utf-8")

    original = Path.read_text

    def _boom(self: Path, *args: object, **kwargs: object) -> str:
        if self.resolve() == ledger.resolve():
            raise OSError("permission denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _boom)
    try:
        loaded = gate.texts_module.load(ledger)
    except OSError:
        return
    assert loaded.main.unreadable, "main must be marked unreadable, not silently empty"
    # Callers that ignore the flag and read status from empty text would invent RUNNING.
    assert gate.read_status(loaded.main.text) == "RUNNING"
    # The public loader must refuse rather than hand that lie to the decision path.
    raised = False
    try:
        gate.ledger_texts(ledger)
    except OSError:
        raised = True
    assert raised, "ledger_texts must fail closed on an unreadable main ledger"


def test_scaffold_has_no_unreachable_second_body() -> None:
    """CR-48: dead code after `return` in scaffold() is a second truth that drifts."""
    tree = ast.parse(_CONTRACT.read_text(encoding="utf-8"))
    scaffold = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "scaffold"
    )
    saw_return = False
    trailing: list[ast.stmt] = []
    for stmt in scaffold.body:
        if saw_return:
            trailing.append(stmt)
        if isinstance(stmt, ast.Return):
            saw_return = True
    assert not trailing, f"scaffold() has {len(trailing)} unreachable statements after return"


def test_same_file_duplicate_finding_ids_are_refused() -> None:
    """CR-44: two `### F1` in one file must be refused, not only cross-file duplicates."""
    gate = _load("bugfixer_gate_st098_st3_dup", _GATE)
    text = (
        "### F1 — first\n"
        "| Field | Value |\n|---|---|\n| Kind | probe |\n\n"
        "### F1 — second\n"
        "| Field | Value |\n|---|---|\n| Kind | probe |\n"
    )
    problems = gate.numbering_problems(text)
    assert any("F1" in problem for problem in problems), problems


def test_docs_paths_drive_documentation_writes(tmp_path: Path) -> None:
    """CR-49: Docs paths classify prose under the prefix without a listed suffix."""
    gate = _load("bugfixer_gate_st098_st3_docs", _GATE)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "bug-fixer.project.md").write_text(
        "Contract version: 1\n"
        "Contract verified by: test\n"
        "Task/bug file: tasks/TASK-*.md\n"
        "Raw dumps: logs/dumps/\n"
        "Docs paths: docs/, notes/\n"
        "Full suite: pytest\n"
        "Test paths: tests/\n"
        "Coverage command: none\n"
        "Min coverage: 75\n"
        "Search: none\n",
        encoding="utf-8",
    )
    ledger = project / "tasks" / "TASK.md"
    ledger.parent.mkdir()
    ledger.write_text("STATUS: RUNNING\n", encoding="utf-8")
    (project / "docs").mkdir()
    # `.html` is not in `_DOC_SUFFIXES`; only Docs paths can classify it as prose.
    target = "docs/guide.html"
    assert gate._is_doc_write(target, ledger, project, "write"), (
        "Docs paths must make prose under the declared prefix a documentation write"
    )
