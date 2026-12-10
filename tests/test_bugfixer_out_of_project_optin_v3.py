"""TASK-120: the boundary lifts only for a proved, canonical, operator-approved path."""

from __future__ import annotations

import hashlib
import importlib
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

_BLOCK = "<!-- out-of-project-writes:begin -->\n{line}\n<!-- out-of-project-writes:end -->\n"
_LINE = "Out-of-project writes: ~/.colima"
_HASH = hashlib.sha256(("bug-fixer/out-of-project-writes/v1\n" + _LINE + "\n").encode()).hexdigest()
_HOME = Path("/outside-a/home")


@pytest.fixture()
def gate():
    if str(jrnl.HOOKS) not in sys.path:
        sys.path.insert(0, str(jrnl.HOOKS))
    return importlib.import_module("bugfixer_gate")


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(_HOME))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "Contract version: 1\n"
        "Contract verified by: agent 2026-12-10 — pytest ran\n\n"
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\nRaw dumps: logs/dumps/\n"
        "## Tests\n\nFull suite: pytest\nTest paths: tests/\n"
        "## Search\n\nSearch: none\n",
        encoding="utf-8",
    )
    ledger = tmp_path / "tasks" / "TASK-120.md"
    ledger.write_text("## Task\nfix\n\nPhase gate: on\n", encoding="utf-8")
    jrnl.set_phase(ledger, 1)
    return ledger


def _approve(ledger, line=_LINE, task_id="TASK-120", sha256=None):
    """Add the fenced line and one append-only grant proof for it."""
    ledger.write_text(
        ledger.read_text(encoding="utf-8") + "\n" + _BLOCK.format(line=line), encoding="utf-8"
    )
    jrnl.append(
        ledger,
        event="out-of-project-grant",
        why="test approval",
        task_id=task_id,
        sha256=sha256 or _HASH,
    )


def _verdict(gate, ledger, tool, args):
    return gate.decide(ledger=ledger, tool=tool, args=args)


def test_proved_path_is_allowed_in_phase_4(gate, project):
    _approve(project)
    jrnl.set_phase(project, 4)
    target = _HOME / ".colima" / "_lima" / "colima" / "vz.pid"
    verdict = _verdict(gate, project, "shell", {"command": f"rm {target}"})
    assert verdict.allow, verdict.reason


def test_same_path_without_a_proof_is_denied_to_the_user(gate, project):
    project.write_text(
        project.read_text(encoding="utf-8") + "\n" + _BLOCK.format(line=_LINE), encoding="utf-8"
    )
    jrnl.set_phase(project, 4)
    verdict = _verdict(
        gate, project, "shell", {"command": f"rm {_HOME / '.colima' / 'vz.pid'}"}
    )
    assert not verdict.allow and verdict.verdict_of == "outside-project"
    assert "operator" in verdict.reason and "allow-outside" in verdict.reason


@pytest.mark.parametrize(
    "line",
    [
        "out-of-project writes: ~/.colima",
        "Out-of-project writes:~/.colima",
        "Out-of-project writes: ~/.colima,~/.gitconfig",
        "Out-of-project writes: /etc",
    ],
)
def test_a_noncanonical_line_fails_closed_even_with_a_matching_hash(gate, project, line):
    digest = hashlib.sha256(("bug-fixer/out-of-project-writes/v1\n" + line + "\n").encode()).hexdigest()
    _approve(project, line=line, sha256=digest)
    jrnl.set_phase(project, 4)
    verdict = _verdict(
        gate, project, "shell", {"command": f"rm {_HOME / '.colima' / 'vz.pid'}"}
    )
    assert not verdict.allow and verdict.verdict_of == "outside-project"


def test_a_similar_line_outside_the_block_fails_closed(gate, project):
    _approve(project)
    project.write_text(
        "Out-of-project writes: ~/.other\n" + project.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    verdict = _verdict(
        gate, project, "shell", {"command": f"rm {_HOME / '.colima' / 'vz.pid'}"}
    )
    assert not verdict.allow


def test_a_proof_from_another_task_or_hash_does_not_unlock(gate, project):
    _approve(project, task_id="TASK-999")
    verdict = _verdict(
        gate, project, "shell", {"command": f"rm {_HOME / '.colima' / 'vz.pid'}"}
    )
    assert not verdict.allow
    _approve(project, sha256="0" * 64)
    verdict = _verdict(
        gate, project, "shell", {"command": f"rm {_HOME / '.colima' / 'vz.pid'}"}
    )
    assert not verdict.allow


def test_one_unlisted_target_denies_the_whole_command(gate, project):
    _approve(project)
    jrnl.set_phase(project, 4)
    verdict = _verdict(
        gate,
        project,
        "shell",
        {"command": f"rm {_HOME / '.colima' / 'vz.pid'} /outside-b/x"},
    )
    assert not verdict.allow and "/outside-b/x" in verdict.reason


def test_system_tree_is_denied_even_in_a_proved_list(gate, project):
    line = "Out-of-project writes: /etc"
    digest = hashlib.sha256(("bug-fixer/out-of-project-writes/v1\n" + line + "\n").encode()).hexdigest()
    _approve(project, line=line, sha256=digest)
    verdict = _verdict(gate, project, "write", {"file_path": "/etc/x"})
    assert not verdict.allow and verdict.verdict_of == "outside-project"


def test_a_symlink_escaping_the_project_is_denied(gate, project, tmp_path):
    """A target spelled inside the project is judged by where its symlink lands."""
    _approve(project)
    jrnl.set_phase(project, 4)
    escaped = tmp_path / "escaped"
    escaped.symlink_to("/outside-b/escape", target_is_directory=True)
    verdict = _verdict(gate, project, "write", {"file_path": str(escaped / "x")})
    assert not verdict.allow and verdict.verdict_of == "outside-project"


def test_phase_1_and_3_still_deny_an_approved_external_write(gate, project):
    _approve(project)
    for phase in (1, 3):
        jrnl.set_phase(project, phase)
        verdict = _verdict(
            gate, project, "write", {"file_path": str(_HOME / ".colima" / "x")}
        )
        assert not verdict.allow and verdict.verdict_of == "phase-ban"


def test_an_agent_invocation_of_the_cli_is_operator_only(gate, project):
    _approve(project)
    verdict = _verdict(
        gate,
        project,
        "shell",
        {"command": f"bugfixer allow-outside {project} add ~/.gitconfig"},
    )
    assert not verdict.allow and verdict.verdict_of == "operator-only"


def test_the_agent_still_cannot_write_the_journal(gate, project):
    _approve(project)
    journal_file = project.with_name(project.name + ".bugfixer.jsonl")
    verdict = _verdict(gate, project, "write", {"file_path": str(journal_file), "content": "x"})
    assert not verdict.allow


def test_inside_project_behaviour_is_unchanged(gate, project):
    _approve(project)
    verdict = _verdict(gate, project, "write", {"file_path": "tests/test_a.py"})
    assert verdict.allow, verdict.reason


def test_skill_documents_operator_only_approval_and_phase_4_write():
    skill = (jrnl.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "bugfixer allow-outside" in skill
    assert "Working on: H<n>" in skill
    assert "operator" in skill and "terminal" in skill


def test_the_allowlist_does_not_lift_system_sudo_or_secret_rules():
    matrix = (jrnl.SKILL_DIR / "references" / "invariant-matrix.json").read_text(encoding="utf-8")
    assert "TASK-120" in matrix
    assert "even when listed" in matrix
