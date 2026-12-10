"""Portability of the skill install (TASK-081 deployment).

The skill has to work on a machine it has never seen: no absolute interpreter path,
no absolute ledger path, no assumption that ``~/.local/bin`` is on ``PATH``. Every
one of those was a real defect found by installing into a scratch project and running
the hook the way Cursor runs it.

The tests below install into a temporary project and *execute the installed hook*, not
the source — an install can copy every file correctly and still be broken because the
exec bit was stripped.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

_SKILL = jrnl.SKILL_DIR
_INSTALL = _SKILL / "install.py"
_VERIFY = _SKILL / "hooks" / "verify_harnesses.py"
_PLUGIN = _SKILL / ".cursor-plugin" / "plugin.json"
_HOOK_TEMPLATE = _SKILL / "hooks" / "hooks-cursor.json"
_WRAPPER = _SKILL / "hooks" / "run-gate.sh"


def _load(name: str, path: Path):
    """Import a module from a file path, registering it for dataclass lookup."""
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


def _install(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the installer with the arguments given."""
    return subprocess.run(
        [sys.executable, str(_INSTALL), *args], text=True, capture_output=True, check=False
    )


def _install_into(project: Path) -> subprocess.CompletedProcess[str]:
    """Install the skill into a project the way an operator would."""

    return subprocess.run(
        [sys.executable, str(_INSTALL), "--target", "cursor", "--project", str(project)],
        text=True,
        capture_output=True,
        check=False,
    )


# --- advice and wiring must agree (TASK-090 CR-26 / CR-39) ---------------
#
# OpenCode gained a host plugin in TASK-079.6. OpenClaw still copied the skill only and printed
# "NOT wired" (CR-39). Once the extension package is placed, saying "not wired" would be the same
# lie CR-26 fixed for OpenCode.


def test_a_wired_target_still_gets_its_restart_line(tmp_path: Path) -> None:
    """The correction must not silence the targets that are wired."""
    result = _install("--target", "cursor", "--project", str(tmp_path), "--dry-run")
    output = (result.stdout + result.stderr).lower()
    assert result.returncode == 0, output
    assert "restart" in output or "new chat" in output, output


def _openclaw_plugin(workspace: Path) -> Path:
    """Where OpenClaw auto-discovers a native extension package."""
    return workspace / ".openclaw" / "extensions" / "bugfixer-gate" / "index.ts"


def test_the_openclaw_target_places_the_host_plugin(tmp_path: Path) -> None:
    """A skill-tree copy is inert for hooks; the gate needs `.openclaw/extensions/<id>/` (CR-39)."""
    result = _install("--target", "openclaw", "--dest", str(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    plugin = _openclaw_plugin(tmp_path)
    assert plugin.is_file(), result.stdout + result.stderr
    text = plugin.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    code = "\n".join(
        line for line in code.splitlines() if not line.strip().startswith("//")
    )
    assert "before_tool_call" in code
    assert "definePluginEntry" in code
    assert "__PYTHON__" not in code and "__GATE__" not in code
    package = plugin.parent / "package.json"
    manifest = plugin.parent / "openclaw.plugin.json"
    assert package.is_file(), "OpenClaw requires package.json with openclaw.extensions"
    assert "openclaw" in package.read_text(encoding="utf-8")
    assert manifest.is_file(), "native OpenClaw plugins require openclaw.plugin.json at the package root"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload.get("id") == "bugfixer-gate", payload


def test_the_openclaw_target_no_longer_reports_an_unwired_gate(tmp_path: Path) -> None:
    """Message and behaviour must agree: a placed package that still says 'not wired' lies."""
    result = _install("--target", "openclaw", "--dest", str(tmp_path), "--dry-run")
    output = (result.stdout + result.stderr).lower()
    assert result.returncode == 0, output
    assert "not wired" not in output, output
    assert "extensions/bugfixer-gate" in output or "bugfixer-gate" in output, output


def test_uninstall_removes_the_openclaw_host_plugin(tmp_path: Path) -> None:
    """A leftover extension would keep loading after the skill (and gate) are gone."""
    assert _install("--target", "openclaw", "--dest", str(tmp_path)).returncode == 0
    assert _install(
        "--target", "openclaw", "--dest", str(tmp_path), "--uninstall"
    ).returncode == 0
    assert not (tmp_path / ".openclaw" / "extensions" / "bugfixer-gate").exists()


def test_installer_clamps_ancestor_dirs_it_creates(tmp_path: Path) -> None:
    """Dirs mkdir(parents=True) creates must not keep umask world bits (TASK-090 CR-40 / §5.9)."""
    previous = os.umask(0o022)
    try:
        result = _install("--target", "cursor", "--project", str(tmp_path))
        assert result.returncode == 0, result.stdout + result.stderr
        for relative in (".cursor", ".cursor/skills"):
            path = tmp_path / relative
            assert path.is_dir(), relative
            mode = path.stat().st_mode & 0o777
            assert mode & 0o007 == 0, f"{relative} kept world bits: {oct(mode)}"
    finally:
        os.umask(previous)


def test_uninstall_one_target_leaves_sibling_harness_hooks(tmp_path: Path) -> None:
    """Uninstalling Claude must not strip Cursor's gate entry (TASK-090 CR-37).

    Measured: `_hook_marker` returned the shared fragment `skills/bug-fixer/hooks/`, and
    uninstall walked every project hook file with that marker — so `--target claude` deleted
    `.cursor/hooks.json` as well.
    """
    assert _install("--target", "cursor", "--project", str(tmp_path)).returncode == 0
    assert _install("--target", "claude", "--project", str(tmp_path)).returncode == 0
    cursor_hooks = tmp_path / ".cursor" / "hooks.json"
    before = cursor_hooks.read_text(encoding="utf-8")
    assert "run-gate.sh" in before

    result = _install("--target", "claude", "--project", str(tmp_path), "--uninstall")
    assert result.returncode == 0, result.stderr
    assert cursor_hooks.is_file(), "Cursor hooks.json was removed by a Claude uninstall"
    after = json.loads(cursor_hooks.read_text(encoding="utf-8"))
    commands = json.dumps(after)
    assert "run-gate.sh" in commands, after
    assert ".cursor/skills/bug-fixer/hooks/" in commands, after


def test_uninstall_does_not_unlink_foreign_harness_config(tmp_path: Path) -> None:
    """An empty owned hook list must not destroy foreign top-level keys (TASK-090 CR-38)."""
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "model": "kept-by-operator",
                "permissions": {"allow": ["Read"]},
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": (
                                        '"${CLAUDE_PROJECT_DIR}/.claude/skills/bug-fixer/'
                                        'hooks/run-gate.sh"'
                                    ),
                                }
                            ],
                        }
                    ]
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / ".claude" / "skills" / "bug-fixer").mkdir(parents=True)

    result = _install("--target", "claude", "--project", str(tmp_path), "--uninstall")
    assert result.returncode == 0, result.stderr
    assert settings.is_file(), "foreign settings.json was unlinked when owned hooks emptied"
    payload = json.loads(settings.read_text(encoding="utf-8"))
    assert payload.get("model") == "kept-by-operator", payload
    assert payload.get("permissions") == {"allow": ["Read"]}, payload
    assert "run-gate.sh" not in json.dumps(payload)


def test_installer_does_not_ship_working_artifacts(tmp_path: Path) -> None:
    """Development checkout noise must not become part of an installed skill (TASK-090 CR-27).

    Measured: `_iter_source_files` excluded `tests/` but still planned `probes/`, `logs/`, and
    root `.coverage` — hundreds of working files on a live checkout. A stand with only those
    shapes keeps the assertion stable when the checkout grows.
    """
    install = _load("bugfixer_install_artifacts", _INSTALL)
    skill = tmp_path / "skill"
    (skill / "hooks").mkdir(parents=True)
    (skill / "probes").mkdir()
    (skill / "logs").mkdir()
    (skill / "tests").mkdir()
    (skill / "SKILL.md").write_text("# skill\n", encoding="utf-8")
    (skill / "hooks" / "gate.py").write_text("x = 1\n", encoding="utf-8")
    (skill / "probes" / "measure.py").write_text("print(1)\n", encoding="utf-8")
    (skill / "logs" / "run.txt").write_text("noise\n", encoding="utf-8")
    (skill / ".coverage").write_text("cov\n", encoding="utf-8")
    (skill / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")

    planned = {path.as_posix() for path in install._iter_source_files(skill)}
    assert "SKILL.md" in planned
    assert "hooks/gate.py" in planned
    forbidden = sorted(
        path
        for path in planned
        if path == ".coverage"
        or path.startswith("probes/")
        or path.startswith("logs/")
        or path.startswith("tests/")
    )
    assert forbidden == [], f"installer still ships working artifacts: {forbidden}"


def _run_hook(project: Path, payload: dict) -> subprocess.CompletedProcess[str]:
    """Execute the *installed* hook wrapper from the project root, as Cursor does."""
    return subprocess.run(
        [str(project / ".cursor" / "skills" / "bug-fixer" / "hooks" / "run-gate.sh")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=str(project),
        check=False,
    )


LEDGER = (
    "## Task\nfix it\n\n"
    "## Clarifications\nQ: a  A: b\nQ: c  A: d\nQ: e  A: f\n\n"
    "FAILING TEST: pytest -> 1 failed\nBASELINE: 5/5\n"
)


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """A scratch project with a contract and a ledger, installed into."""
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "# contract\n\n## Ledger\n\n- Task/bug file: tasks/TASK-*.md\nTest paths: tests\n"
        "Full suite: make test\nContract verified by: agent 2026-11-27 — confirmed\n",
        encoding="utf-8",
    )
    (tasks / "TASK-100.md").write_text(LEDGER, encoding="utf-8")
    jrnl.append(tasks / "TASK-100.md", event="advance", **{"from": 1, "to": 1})
    result = _install_into(tmp_path)
    assert result.returncode == 0, result.stderr
    return tmp_path


# --- the install is portable ------------------------------------------------


def test_plugin_manifest_matches_the_documented_schema() -> None:
    """A Cursor plugin needs ``.cursor-plugin/plugin.json`` with a kebab-case name."""
    manifest = json.loads(_PLUGIN.read_text(encoding="utf-8"))
    assert manifest["name"] == "bug-fixer"
    assert manifest["version"].startswith("3.")
    assert manifest["hooks"].endswith(".json")
    # The root SKILL.md is the skill; a `skills` field would disable that fallback.
    assert "skills" not in manifest


def test_plugin_hook_uses_a_relative_path() -> None:
    """A plugin hook cannot embed an interpreter path that differs per machine."""
    hooks = json.loads(_HOOK_TEMPLATE.read_text(encoding="utf-8"))
    entry = hooks["hooks"]["preToolUse"][0]
    assert entry["command"].startswith("./hooks/")
    assert entry["failClosed"] is True
    assert "__PYTHON__" not in entry["command"]
    assert "__GATE__" not in entry["command"]


def test_wrapper_is_executable_in_the_source_tree() -> None:
    """The exec bit has to survive the copy, so it has to be set at the source."""
    mode = _WRAPPER.stat().st_mode
    assert mode & stat.S_IXUSR, "run-gate.sh is not executable in the repository"


def test_installer_writes_a_project_hook_per_harness(project: Path) -> None:
    """Each harness gets its own config file, all pointing at one wrapper.

    The wrapper — not the config — decides behaviour, so the harness difference lives
    entirely in the file shape.
    """
    rendered = {
        "cursor": project / ".cursor" / "hooks.json",
        "claude": project / ".claude" / "settings.json",
        "codex": project / ".codex" / "hooks.json",
    }
    for harness, path in rendered.items():
        subprocess.run(
            [sys.executable, str(_INSTALL), "--target", harness, "--project", str(project)],
            text=True,
            capture_output=True,
            check=False,
        )
        assert path.is_file(), f"{harness} hook config was not written"
        body = path.read_text(encoding="utf-8")
        assert "bug-fixer/hooks/run-gate.sh" in body
        # No install-time absolute path: the harness supplies the project directory.
        assert str(project) not in body


def test_cursor_and_claude_templates_use_their_documented_project_variable() -> None:
    """A baked-in path breaks the moment the skill is installed elsewhere."""
    cursor = json.loads((_SKILL / "hooks" / "cursor.hooks.json").read_text(encoding="utf-8"))
    claude = json.loads((_SKILL / "hooks" / "claude.settings.json").read_text(encoding="utf-8"))
    codex = json.loads((_SKILL / "hooks" / "codex.hooks.json").read_text(encoding="utf-8"))

    assert "CURSOR_PROJECT_DIR" in cursor["hooks"]["preToolUse"][0]["command"]
    assert "CLAUDE_PROJECT_DIR" in claude["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    # Codex documents no project variable, so the repo root is resolved at run time.
    assert "rev-parse --show-toplevel" in codex["hooks"]["PreToolUse"][0]["hooks"][0]["command"]


def test_installer_preserves_foreign_hooks(tmp_path: Path) -> None:
    """Replacing a project's hooks file would delete work this installer cannot see."""
    (tmp_path / ".cursor").mkdir()
    foreign = {
        "version": 1,
        "hooks": {
            "preToolUse": [{"command": "./hooks/mine.sh", "matcher": "Shell"}],
            "postToolUse": [{"command": "./hooks/audit.sh"}],
        },
    }
    (tmp_path / ".cursor" / "hooks.json").write_text(json.dumps(foreign), encoding="utf-8")

    assert _install_into(tmp_path).returncode == 0

    merged = json.loads((tmp_path / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert merged["hooks"]["postToolUse"] == foreign["hooks"]["postToolUse"]
    commands = [item["command"] for item in merged["hooks"]["preToolUse"]]
    assert "./hooks/mine.sh" in commands
    assert any("run-gate.sh" in command for command in commands)


def test_installer_is_idempotent_for_the_hook(project: Path) -> None:
    """Running the installer twice must not stack duplicate hook entries."""
    assert _install_into(project).returncode == 0
    hooks = json.loads((project / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    commands = [item["command"] for item in hooks["hooks"]["preToolUse"]]
    assert sum(1 for command in commands if "run-gate.sh" in command) == 1


def test_installed_wrapper_keeps_its_exec_bit(project: Path) -> None:
    """A hook that cannot execute is a fail-closed block on every tool call."""
    wrapper = project / ".cursor" / "skills" / "bug-fixer" / "hooks" / "run-gate.sh"
    mode = wrapper.stat().st_mode
    assert mode & stat.S_IXUSR, "install stripped +x from the hook wrapper"
    assert not mode & stat.S_IXOTH, "world may not execute it (permission policy §5.9)"


def test_no_absolute_paths_are_written_by_the_installer(project: Path) -> None:
    """Nothing machine-specific may be baked into the installed tree."""
    for relative in (".cursor/hooks.json",):
        text = (project / relative).read_text(encoding="utf-8")
        assert str(Path.home()) not in text, f"{relative} bakes a home path"
        assert str(project) not in text, f"{relative} bakes the install path"


# --- the installed hook actually runs ---------------------------------------


def test_installed_hook_denies_a_production_write(project: Path) -> None:
    """The end-to-end claim: install, run as the harness runs it, get a deny."""
    result = _run_hook(
        project,
        {
            "hook_event_name": "preToolUse",
            "cwd": str(project),
            "tool_name": "Write",
            "tool_input": {"file_path": "src/app.py"},
        },
    )
    assert result.returncode == 2, result.stderr
    assert json.loads(result.stdout)["permission"] == "deny"


def test_installed_hook_allows_a_test_write(project: Path) -> None:
    """The negative control: a gate that denies everything is not a gate."""
    result = _run_hook(
        project,
        {
            "hook_event_name": "preToolUse",
            "cwd": str(project),
            "tool_name": "Write",
            "tool_input": {"file_path": "tests/test_app.py"},
        },
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["permission"] == "allow"


# --- ledger discovery without an embedded path ------------------------------


def test_gate_discovers_the_ledger_from_the_contract(project: Path) -> None:
    """No ``__LEDGER__`` placeholder: the contract names the pattern instead."""
    gate = _load("bugfixer_gate_portable", _SKILL / "hooks" / "bugfixer_gate.py")
    found = gate.discover_ledger(project)
    assert found is not None
    assert found.name == "TASK-100.md"


def test_gate_refuses_loudly_when_the_contract_is_absent(tmp_path: Path) -> None:
    """No contract means no run this gate can prove — and saying so is the point.

    Returning ``None`` made "I was wired here by mistake" indistinguishable from "no bug-fixer
    run is active", which is how a missing contract used to allow every write. The exception
    carries the command that creates one.
    """
    gate = _load("bugfixer_gate_portable2", _SKILL / "hooks" / "bugfixer_gate.py")
    with pytest.raises(gate.ContractMissingError) as excinfo:
        gate.discover_ledger(tmp_path)
    assert "bugfixer init" in str(excinfo.value)


def test_gate_refuses_an_ambiguous_match_with_both_names(tmp_path: Path) -> None:
    """Two equally new ledgers would attach the run to an arbitrary bug, so the gate stops.

    It used to return ``None`` here, which ``decide`` read as "no run under way" and allowed
    every write. Guessing which bug is being fixed is wrong, and so is silence: the operator
    gets both candidates and the way to choose (spec §0).
    """
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n", encoding="utf-8"
    )
    for name in ("TASK-1.md", "TASK-2.md"):
        path = tasks / name
        path.write_text("## Task\nx\n", encoding="utf-8")
        os.utime(path, (1_700_000_000, 1_700_000_000))

    gate = _load("bugfixer_gate_portable3", _SKILL / "hooks" / "bugfixer_gate.py")
    with pytest.raises(gate.LedgerNotFoundError) as excinfo:
        gate.discover_ledger(tmp_path)
    message = str(excinfo.value)
    assert "TASK-1.md" in message and "TASK-2.md" in message
    assert "--ledger" in message


def test_gate_prefers_the_newest_ledger(tmp_path: Path) -> None:
    """The bug being worked on is the most recently touched task file."""
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n", encoding="utf-8"
    )
    old = tasks / "TASK-1.md"
    new = tasks / "TASK-2.md"
    old.write_text("## Task\nold\n", encoding="utf-8")
    new.write_text("## Task\nnew\n", encoding="utf-8")
    os.utime(old, (1_600_000_000, 1_600_000_000))
    os.utime(new, (1_700_000_000, 1_700_000_000))

    gate = _load("bugfixer_gate_portable4", _SKILL / "hooks" / "bugfixer_gate.py")
    found = gate.discover_ledger(tmp_path)
    assert found is not None and found.name == "TASK-2.md"


# --- a retired ledger is not a run (F33, ST-25) -----------------------------


def _project_with(tmp_path: Path, ledgers: dict[str, str], *, stamp: int = 1_700_000_000) -> Path:
    """Write a contract and a set of ledgers with increasing mtimes.

    Args:
        tmp_path: Stand directory.
        ledgers: File name -> contents, written in insertion order.
        stamp: First mtime; each later file is one second newer.

    Returns:
        The project directory.
    """
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tmp_path / "bug-fixer.project.md").write_text(
        "## Ledger\n\n- Task/bug file: tasks/TASK-*.md\n", encoding="utf-8"
    )
    for offset, (name, body) in enumerate(ledgers.items()):
        path = tasks / name
        path.write_text(body, encoding="utf-8")
        os.utime(path, (stamp + offset, stamp + offset))
    return tmp_path


def test_a_retired_ledger_is_not_discovered_even_when_it_is_the_newest(tmp_path: Path) -> None:
    """Marking a task superseded touches the file; that must not promote it to the gate's ledger.

    F33 in one sentence: retiring TASK-080 made it eight seconds newer than the ledger the work
    belonged to, so the gate policed a closed task — and refused the CHANGELOG of a live run for
    the absence of green markers that were in the other file.
    """
    project = _project_with(
        tmp_path,
        {
            "TASK-1-live.md": "# TASK-1 — live\n\n## Status\n\nopen\n",
            "TASK-2-retired.md": "# TASK-2 — retired\n\n⛔ **Superseded 2026-11-29.**\n",
        },
    )

    gate = _load("bugfixer_gate_retired1", _SKILL / "hooks" / "bugfixer_gate.py")
    found = gate.discover_ledger(project)
    assert found is not None and found.name == "TASK-1-live.md", (
        "the retired ledger is newer, so picking it would prove the filter is not applied"
    )


def test_a_withdrawn_row_in_a_live_ledger_does_not_retire_it(tmp_path: Path) -> None:
    """``⛔`` marks a withdrawn sub-task in live tasks far more often than a retirement.

    Measured over 131 ledgers: a whole-file marker rule would have excluded three live ones
    (`TASK-071`, `TASK-073.1.5`, `TASK-079.2`). The marker only retires a ledger when it stands at
    the start of a line in the header and the line says the ledger itself is closed.

    Two shapes are asserted, because the first alone passed for the wrong reason: a table row does not
    begin with the phrase even after the marker is stripped, so a rule that lost the header limit would
    still answer correctly. The second shape — the phrase at the start of a line, deep in a live
    ledger's body — is what a missing header limit actually gets wrong.
    """
    gate = _load("bugfixer_gate_retired2", _SKILL / "hooks" / "bugfixer_gate.py")
    table_row = (
        "# TASK-3 — live work\n\n## Status\n\nopen\n\n"
        "| ST-3 | withdraw the idea | ⛔ **withdrawn after research** |\n"
    )
    assert gate.ledger_is_retired(table_row) is False

    late_banner = (
        "# TASK-4 — live work\n\n## Status\n\nopen\n\n"
        + "".join(f"### H{n} — a hypothesis\n| Rank | {n} |\n\n" for n in range(1, 12))
        + "⛔ **Superseded 2026-06-01 by TASK-9** — this paragraph is historical.\n"
    )
    assert gate.ledger_is_retired(late_banner) is False, (
        "a closure phrase in the body of a live ledger is history, not a retirement; only the header "
        "declares the ledger itself closed"
    )


def test_a_retired_ledger_is_stated_rather_than_silently_skipped(tmp_path: Path) -> None:
    """When every candidate is retired there is no run, and the refusal says so."""
    project = _project_with(
        tmp_path, {"TASK-1-done.md": "# TASK-1\n\n⏸ **Superseded** (2026-06-12).\n"}
    )

    gate = _load("bugfixer_gate_retired3", _SKILL / "hooks" / "bugfixer_gate.py")
    with pytest.raises(gate.LedgerNotFoundError) as excinfo:
        gate.discover_ledger(project)
    assert "retired" in str(excinfo.value)


# --- the refusal names a path the ledger can take (ST-25) -------------------


TOOLING_LEDGER = "# Tooling task\n\n## Status\n\nNo attempt and no hypothesis here.\n"

BUGFIX_LEDGER = (
    "# Bug\n\n"
    "FAILING TEST: pytest tests/x.py -> 1 failed\n"
    "BASELINE: 10/10\n\n"
    "### H0 — cache invalidated too early\n\n"
    "| Field | Value |\n|---|---|\n| Rank | 1 |\n| Proposed | F2 |\n| Origin | description |\n"
    "| Mechanism | m |\n| Prediction | p |\n\n"
    "Working on: H0\n"
)


def test_a_tooling_ledger_is_told_about_the_switch_not_an_impossible_advance() -> None:
    """``advance 4 --edge FIRST_GUESS`` cannot pass the guards of a ledger with no ``### H0``.

    Advice is part of a refusal, so it has to be reachable: F33 measured 4 of 4 advised edges
    refused for both ledgers the gate was asked about, while `Phase gate: off` — the documented exit
    for a tooling task — was never mentioned.
    """
    gate = _load("bugfixer_gate_advice1", _SKILL / "hooks" / "bugfixer_gate.py")
    refusal = gate._phase_ban_refusal(1, TOOLING_LEDGER)
    assert "Phase gate: off" in refusal
    assert "advance 4" not in refusal


def test_a_bugfix_ledger_still_gets_the_advance_advice() -> None:
    """The reachable path for a bug-fix run is the transition, and it keeps its old wording."""
    gate = _load("bugfixer_gate_advice2", _SKILL / "hooks" / "bugfixer_gate.py")
    refusal = gate._phase_ban_refusal(1, BUGFIX_LEDGER)
    assert "advance 4" in refusal
    assert "Phase gate: off" not in refusal


@pytest.mark.parametrize(
    "body",
    [
        "# Bug\n\n### H0 — a hypothesis, no attempt yet\n\n| Rank | 1 |\n",
        "# Bug\n\nAttempt 1 consumed\n",
        "# Bug\n\nFAILING TEST: pytest -> 1 failed\n",
        "# Bug\n\nBASELINE: 5/5\n",
    ],
    ids=[
        "hypothesis-without-attempt",
        "attempt-without-hypothesis",
        "reproduction-without-hypothesis",
        "baseline-without-hypothesis",
    ],
)
def test_an_early_bugfix_run_is_never_called_tooling(body: str) -> None:
    """Any one signal is enough, so a run that has started is never sent to the switch.

    The last two matter most: phase 1's job is to write a `FAILING TEST:` line and a `BASELINE:`, so a
    ledger can legitimately hold those and nothing else. A rule that only looked at attempts and
    hypotheses sent an agent that had just finished phase 1 to the emergency switch — the suite caught
    it in `test_the_phase_one_refusal_names_a_command_that_exists`.
    """
    gate = _load("bugfixer_gate_advice3", _SKILL / "hooks" / "bugfixer_gate.py")
    assert gate.is_tooling_ledger(body) is False
    assert "advance 4" in gate._phase_ban_refusal(1, body)


# --- the verifier tells the truth ------------------------------------------


def test_verifier_reports_a_binary_outside_path(monkeypatch) -> None:
    """``shutil.which`` alone called ``cursor-agent`` missing while it was installed.

    The stand is inside the plugin: a test must never write into the operator's home just to
    prove a classifier. ``shutil.which`` is pinned to a miss because this machine happens to
    have ``~/.local/bin`` on PATH — that is environment, not the rule under test.
    """
    module = _load("verify_harnesses_test", _VERIFY)
    stand = _SKILL / "logs" / "stands" / "task120-off-path"
    stand.mkdir(parents=True, exist_ok=True)
    fake = stand / "definitely-not-on-path-tool"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o700)
    monkeypatch.setattr(module, "_OFF_PATH_DIRS", (stand,))
    monkeypatch.setattr(module.shutil, "which", lambda binary: None)
    try:
        row = module._classify("cursor", "definitely-not-on-path-tool", stand / "no-config.json")
        assert row.verdict == "found-outside-path"
        assert row.installed is True
    finally:
        fake.unlink()


def test_verifier_never_reports_an_unobserved_pass() -> None:
    """A missing harness must not read as verified.

    The count must track ``hook-runs`` rows (CR-57). Asserting a constant ``0 of 5`` could never
    detect a counter stuck on a dead ``verified`` label.
    """
    result = subprocess.run(
        [sys.executable, str(_VERIFY)], text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "NOT a pass" in result.stdout
    match = re.search(r"verified denies:\s*(\d+)\s+of\s+(\d+)", result.stdout)
    assert match, result.stdout
    reported = int(match.group(1))
    # Verdict column values in the matrix table (one per harness row).
    table_hook_runs = len(
        re.findall(r"^\S+\s+(?:True|False)\s+\S+\s+hook-runs\s+", result.stdout, re.M)
    )
    assert reported == table_hook_runs, (
        f"verified denies={reported} but table hook-runs rows={table_hook_runs}: {result.stdout}"
    )


# --- OpenCode V2: the gate is wired by the installer (TASK-079.6) -------------
#
# Measured on OpenCode 2.4.3: `--target opencode` copied the skill and wrote the rule, and the gate
# protected nothing — the installer placed no plugin and said so. A skill that installs and does not
# enforce is the failure mode this target had, and the V2 plugin is the missing half.


def _opencode_plugin(project: Path) -> Path:
    """Where the V2 plugin must land for OpenCode to auto-discover it."""
    return project / ".opencode" / "plugins" / "bugfixer-gate" / "index.ts"


def test_the_opencode_target_places_the_v2_plugin(tmp_path: Path) -> None:
    """The plugin directory is the only thing OpenCode V2 auto-discovers; a copy elsewhere is inert."""
    result = _install("--target", "opencode", "--project", str(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    plugin = _opencode_plugin(tmp_path)
    assert plugin.is_file(), result.stdout
    text = plugin.read_text(encoding="utf-8")
    assert "Plugin.define" in text
    assert "execute.before" in text
    # The deny channel is a thrown error; on a V2 older than this the host logs it and runs the call.
    assert "2.0.29" in text
    # The declaration the gate needs to recognise `<server>_<tool>` MCP tools.
    assert "mcp_servers" in text
    # The gate is resolved from the installed skill, never from an absolute build path.
    assert "bugfixer_gate.py" in text
    assert str(_SKILL) not in text


def test_the_opencode_target_no_longer_reports_an_unwired_gate(tmp_path: Path) -> None:
    """The message and the behaviour must agree: a wired target that still says "not wired" lies."""
    result = _install("--target", "opencode", "--project", str(tmp_path), "--dry-run")
    output = (result.stdout + result.stderr).lower()
    assert result.returncode == 0, output
    assert "gate is not wired" not in output, output
    assert "plugins/bugfixer-gate" in output, output


def test_uninstall_removes_the_v2_plugin(tmp_path: Path) -> None:
    """A plugin left behind after removal points at a deleted gate and refuses every call."""
    assert _install("--target", "opencode", "--project", str(tmp_path)).returncode == 0
    assert _install(
        "--target", "opencode", "--project", str(tmp_path), "--uninstall"
    ).returncode == 0
    assert not (tmp_path / ".opencode" / "plugins" / "bugfixer-gate").exists()


def test_the_installed_plugin_is_readable_only_by_its_owner_and_group(tmp_path: Path) -> None:
    """Same cap as the rest of the tree: no world access (repo rule 5.9)."""
    assert _install("--target", "opencode", "--project", str(tmp_path)).returncode == 0
    plugin = _opencode_plugin(tmp_path)
    assert plugin.stat().st_mode & 0o007 == 0, oct(plugin.stat().st_mode)
