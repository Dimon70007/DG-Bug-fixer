"""TASK-120: only the operator's terminal can grant an out-of-project path."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_CLI = jrnl.SKILL_DIR / "bin" / "bugfixer"

CONTRACT = (
    "Contract version: 1\n"
    "Contract verified by: agent 2026-12-10 — pytest ran\n\n"
    "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\nRaw dumps: logs/dumps/\n"
    "## Tests\n\nFull suite: pytest\nTest paths: tests/\n"
    "## Search\n\nSearch: none\n"
)


def _cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run the single entry point the way an operator does: from the project."""
    return subprocess.run(
        [sys.executable, str(_CLI), *args],
        text=True,
        capture_output=True,
        check=False,
        cwd=str(cwd),
    )


def _project(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "tasks").mkdir(exist_ok=True)
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "bug-fixer.project.md").write_text(CONTRACT, encoding="utf-8")
    ledger = tmp_path / "tasks" / "TASK-120.md"
    ledger.write_text("## Task\nfix colima\n\nPhase gate: on\n", encoding="utf-8")
    return tmp_path, ledger


def test_operator_cli_writes_one_canonical_block_proof_and_mirror(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/outside-a/home")
    project, ledger = _project(tmp_path)
    result = _cli("allow-outside", str(ledger), "add", "~/.gitconfig", "~/.colima", cwd=project)
    assert result.returncode == 0, result.stderr
    text = ledger.read_text(encoding="utf-8")
    assert text.count("<!-- out-of-project-writes:begin -->") == 1
    assert "Out-of-project writes: ~/.colima, ~/.gitconfig\n" in text
    records = jrnl.read(ledger)
    proof = [record for record in records if record["event"] == "out-of-project-grant"]
    assert len(proof) == 1
    assert proof[0]["task_id"] == "TASK-120"
    assert proof[0]["sha256"] and len(proof[0]["sha256"]) == 64
    main = project / ".dg_bug_fixer" / "tasks" / "TASK-120" / "main.md"
    assert "Out-of-project writes: ~/.colima, ~/.gitconfig" in main.read_text(encoding="utf-8")


def test_second_approval_merges_paths_and_appends_the_new_proof(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/outside-a/home")
    project, ledger = _project(tmp_path)
    assert _cli("allow-outside", str(ledger), "add", "~/.colima", cwd=project).returncode == 0
    assert _cli("allow-outside", str(ledger), "add", "~/.gitconfig", cwd=project).returncode == 0
    text = ledger.read_text(encoding="utf-8")
    assert text.count("<!-- out-of-project-writes:begin -->") == 1
    assert "Out-of-project writes: ~/.colima, ~/.gitconfig\n" in text
    proofs = [record for record in jrnl.read(ledger) if record["event"] == "out-of-project-grant"]
    assert len(proofs) == 2  # append-only: the newest proof wins at the gate


def test_cli_refuses_system_dirs_relative_paths_and_a_malformed_existing_block(tmp_path):
    project, ledger = _project(tmp_path)
    for raw in ("/etc", "relative/x", "/", "~", "~/.a,b"):
        result = _cli("allow-outside", str(ledger), "add", raw, cwd=project)
        assert result.returncode == 2, raw
        assert "invalid path" in result.stderr or "reserved" in result.stderr
        assert not ledger.with_name(ledger.name + ".bugfixer.jsonl").exists()
    ledger.write_text(
        ledger.read_text(encoding="utf-8") + "\nOut-of-project writes: ~/.colima\n",
        encoding="utf-8",
    )
    result = _cli("allow-outside", str(ledger), "add", "~/.colima", cwd=project)
    assert result.returncode == 2
    assert "outside the block" in result.stderr


def test_remirror_refreshes_the_projection_and_keeps_live_main_state(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/outside-a/home")
    project, ledger = _project(tmp_path)
    assert _cli("allow-outside", str(ledger), "add", "~/.colima", cwd=project).returncode == 0
    main = project / ".dg_bug_fixer" / "tasks" / "TASK-120" / "main.md"
    main.write_text(
        main.read_text(encoding="utf-8") + "\n### F1 — live finding\n", encoding="utf-8"
    )
    ledger.write_text(
        ledger.read_text(encoding="utf-8").replace("~/.colima", "~/.gitconfig"), encoding="utf-8"
    )
    assert _cli("mirror", str(ledger), cwd=project).returncode == 0
    mirrored = main.read_text(encoding="utf-8")
    assert "~/.gitconfig" in mirrored and "~/.colima" not in mirrored
    assert "### F1 — live finding" in mirrored
