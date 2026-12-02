"""TASK-091 ST-3: mirror a user task into ``.dg_bug_fixer/tasks/<id>/``."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
if str(PLUGIN / "lib") not in sys.path:
    sys.path.insert(0, str(PLUGIN / "lib"))

from bugfixer import ledger_texts, mirror  # noqa: E402


def _fixture_ledger(tmp_path: Path) -> Path:
    """TASK-090-shaped ledger: table rows, inline reports, no directory."""
    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    rows = "\n".join(
        f"| ST-{i} | Subtask {i} | [`ST-{i}.md`](missing/ST-{i}.md) | ⬜ open |"
        for i in range(1, 4)
    )
    text = (
        "STATUS: RUNNING\n\n"
        "# TASK-090 fixture\n\n"
        "## Task\n\n"
        "operator words verbatim\n\n"
        "## Subtasks\n\n"
        "| # | Subtask | File | Status |\n"
        "|---|---|---|---|\n"
        f"{rows}\n\n"
        "## Report — ST-1, 2026-11-30\n\n"
        "full report for ST-1\n"
    )
    path = tmp_path / "TASK-090-fixture.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_phase1_mirrors_existing_ledger_without_rewriting_user_file(tmp_path: Path) -> None:
    """User file bytes are identical after mirror; sub-files exist under .dg_bug_fixer."""
    user = _fixture_ledger(tmp_path)
    before = user.read_bytes()
    digest_before = hashlib.sha256(before).hexdigest()
    result = mirror.build_mirror(user, project=tmp_path)
    assert user.read_bytes() == before
    assert result.user_hash == digest_before
    assert result.main.is_file()
    assert len(result.subtasks) == 3
    assert all(path.is_file() for path in result.subtasks)
    assert (result.root / ".source.json").is_file()
    assert "operator words verbatim" in result.main.read_text(encoding="utf-8")


def test_mirror_is_idempotent_when_user_file_unchanged(tmp_path: Path) -> None:
    """A second mirror of an unchanged file keeps the user file and hash stable."""
    user = _fixture_ledger(tmp_path)
    first = mirror.build_mirror(user, project=tmp_path)
    before = user.read_bytes()
    main_before = first.main.read_text(encoding="utf-8")
    second = mirror.build_mirror(user, project=tmp_path)
    assert user.read_bytes() == before
    assert second.user_hash == first.user_hash
    assert mirror.check_mirror(user, project=tmp_path) == mirror.EXIT_OK
    assert second.main.read_text(encoding="utf-8") == main_before


def test_remirror_preserves_live_main_findings(tmp_path: Path) -> None:
    """TASK-092 ST-2: re-mirror must not wipe findings written into mirror main.md."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    marker = "### F1 — live finding that must survive remirror\nbody\n"
    result.main.write_text(
        result.main.read_text(encoding="utf-8") + "\n" + marker,
        encoding="utf-8",
    )
    mirror.build_mirror(user, project=tmp_path)
    assert marker.strip() in result.main.read_text(encoding="utf-8")


def test_mirror_preserves_finding_heading_multiset(tmp_path: Path) -> None:
    """### F<n> headings are not invented or destroyed by the mirror step."""
    user = _fixture_ledger(tmp_path)
    user.write_text(
        user.read_text(encoding="utf-8") + "\n### F1 — note\nbody\n",
        encoding="utf-8",
    )
    before = set(re.findall(r"^### F\d+", user.read_text(encoding="utf-8"), re.MULTILINE))
    mirror.build_mirror(user, project=tmp_path)
    after = set(re.findall(r"^### F\d+", user.read_text(encoding="utf-8"), re.MULTILINE))
    assert before == after


def test_mirror_check_detects_user_edit(tmp_path: Path) -> None:
    """Phase-3 check exits 3 when the user file changes."""
    user = _fixture_ledger(tmp_path)
    mirror.build_mirror(user, project=tmp_path)
    user.write_text(user.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")
    assert mirror.check_mirror(user, project=tmp_path) == mirror.EXIT_CHANGED


def test_write_back_appends_brief_section(tmp_path: Path) -> None:
    """Write-back appends a marked brief section with a pointer."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    before = user.read_bytes()
    mirror.append_brief_report(
        user,
        subtask="ST-1",
        verdict="CONFIRMED — cause found",
        full_report_path=result.subtasks[0],
        project=tmp_path,
    )
    text = user.read_text(encoding="utf-8")
    assert text.encode("utf-8").startswith(before) or before.decode("utf-8") in text
    assert "## Bug-fixer report — ST-1" in text
    assert str(result.subtasks[0]) in text
    assert mirror.check_mirror(user, project=tmp_path) == mirror.EXIT_OK


def test_brief_report_cli_publishes_pointer(tmp_path: Path) -> None:
    """The documented CLI reports success only after the user pointer exists."""
    import subprocess

    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    completed = subprocess.run(
        [
            sys.executable,
            str(PLUGIN / "bin" / "bugfixer"),
            "mirror",
            str(user),
            "--brief-report",
            "--subtask",
            "ST-1",
            "--verdict",
            "CONFIRMED — cause found",
            "--full-report",
            str(result.subtasks[0]),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert "## Bug-fixer report — ST-1" in user.read_text(encoding="utf-8")


def test_write_back_without_full_report_fails_before_user_file_write(tmp_path: Path) -> None:
    """A missing full mirror report cannot be published as a completed subtask."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    before = user.read_bytes()

    with pytest.raises(FileNotFoundError):
        mirror.append_brief_report(
            user,
            subtask="ST-1",
            verdict="CONFIRMED — cause found",
            full_report_path=result.root / "ST-1-missing.md",
            project=tmp_path,
        )

    assert user.read_bytes() == before
    assert "Bug-fixer report" not in user.read_text(encoding="utf-8")


def test_brief_report_is_required_before_next_subtask_can_be_published(
    tmp_path: Path,
) -> None:
    """A failed write-back must fail instead of allowing the next subtask to proceed."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    missing_user = tmp_path / "TASK-090-missing.md"

    with pytest.raises(FileNotFoundError):
        mirror.append_brief_report(
            missing_user,
            subtask="ST-1",
            verdict="CONFIRMED — cause found",
            full_report_path=result.subtasks[0],
            project=tmp_path,
        )

    assert "## Bug-fixer report — ST-1" not in user.read_text(encoding="utf-8")


def test_subtask_path_for_id_does_not_confuse_st1_with_st10() -> None:
    """TASK-092 ST-5: ST-1 must not match ST-10-….md."""
    paths = [
        Path("ST-10-later.md"),
        Path("ST-1-first.md"),
        Path("ST-2-second.md"),
    ]
    assert mirror._subtask_path_for_id(paths, "ST-1") == paths[1]
    assert mirror._subtask_path_for_id(paths, "ST-10") == paths[0]


def test_advance_1_to_2_refuses_when_broken_links_lack_a_mirror(tmp_path: Path) -> None:
    """TASK-090 shape without ``bugfixer mirror`` cannot leave phase 1."""
    import importlib.util
    import sys

    user = _fixture_ledger(tmp_path)
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_state_cov", hooks / "bugfixer_gate_state.py"
    )
    assert spec and spec.loader
    state = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = state
    spec.loader.exec_module(state)
    problem = state._mirror_transition_problem(user, 1, 2)
    assert problem is not None
    assert "bugfixer mirror" in problem
    assert "Broken links" in problem or "missing/" in problem


def test_advance_2_to_3_refuses_when_user_file_changed_after_mirror(tmp_path: Path) -> None:
    """Hash check at 2→3 refuses a drifted user file."""
    import importlib.util
    import sys

    user = _fixture_ledger(tmp_path)
    mirror.build_mirror(user, project=tmp_path)
    user.write_text(user.read_text(encoding="utf-8") + "\nextra line\n", encoding="utf-8")
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_state_cov2", hooks / "bugfixer_gate_state.py"
    )
    assert spec and spec.loader
    state = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = state
    spec.loader.exec_module(state)
    problem = state._mirror_transition_problem(user, 2, 3)
    assert problem is not None
    assert "changed since the mirror" in problem or "mirror --check" in problem


def test_advance_2_to_3_on_mirror_main_refuses_when_user_file_changed(
    tmp_path: Path,
) -> None:
    """Review F2: hash check runs when advancing the *mirror* ledger, not only the user file."""
    import importlib.util
    import sys

    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    user.write_text(user.read_text(encoding="utf-8") + "\ndrift\n", encoding="utf-8")
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_state_f2", hooks / "bugfixer_gate_state.py"
    )
    assert spec and spec.loader
    state = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = state
    spec.loader.exec_module(state)
    problem = state._mirror_transition_problem(result.main, 2, 3)
    assert problem is not None
    assert "changed since the mirror" in problem or "mirror --check" in problem
    assert "invariant 57" in problem


def test_advance_2_to_3_is_silent_when_links_resolve(tmp_path: Path) -> None:
    """Already-split ledgers with working links skip the mirror gate entirely."""
    import importlib.util
    import sys

    (tmp_path / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    sub = tmp_path / "TASK-700"
    sub.mkdir()
    (sub / "ST-1.md").write_text("### F1 — x\n", encoding="utf-8")
    ledger = tmp_path / "TASK-700.md"
    ledger.write_text(
        "STATUS: RUNNING\n\n## Subtasks\n\n"
        "| # | Subtask | File | Status |\n"
        "|---|---|---|---|\n"
        "| ST-1 | isolate | [`ST-1.md`](TASK-700/ST-1.md) | ⬜ open |\n",
        encoding="utf-8",
    )
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_state_cov3", hooks / "bugfixer_gate_state.py"
    )
    assert spec and spec.loader
    state = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = state
    spec.loader.exec_module(state)
    assert state._mirror_transition_problem(ledger, 1, 2) is None
    assert state._mirror_transition_problem(ledger, 2, 3) is None


def test_mirror_subtask_links_resolve_beside_main(tmp_path: Path) -> None:
    """Table File links must open files next to main.md (not under a nested main/)."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    text = result.main.read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)]+)\)", text)
    assert links, "mirror main.md has no File links"
    for link in links:
        assert not link.startswith("main/"), f"broken nested link: {link}"
        target = (result.main.parent / link).resolve()
        assert target.is_file(), f"link does not resolve: {link} -> {target}"
    assert ledger_texts.task_directory(result.main) == result.main.parent
    assert ledger_texts.record_files(result.main) == list(result.subtasks)


def test_mirror_materializes_numeric_declared_subtasks_and_preserves_status(
    tmp_path: Path,
) -> None:
    """TASK-095 ST-5: existing numeric subtask rows become separate mirrored files."""
    (tmp_path / "bug-fixer.project.md").write_text(
        "Test paths: tests/\n", encoding="utf-8"
    )
    user = tmp_path / "TASK-096-fixture.md"
    user.write_text(
        "# TASK-096 fixture\n\n"
        "## Task\n\noperator words\n\n"
        "## Subtasks\n\n"
        "| # | Subtask | Status |\n"
        "|---|---|---|\n"
        "| 096.1 | first runtime | ❌ rejected |\n"
        "| 096.2 | second runtime | ⬜ open |\n",
        encoding="utf-8",
    )

    result = mirror.build_mirror(user, project=tmp_path)

    assert len(result.subtasks) == 2
    assert all(path.is_file() for path in result.subtasks)
    main_text = result.main.read_text(encoding="utf-8")
    assert "❌ rejected" in main_text
    assert "⬜ open" in main_text
    for path in result.subtasks:
        assert path.name in main_text
        assert (result.main.parent / path.name).is_file()


def test_mirrored_subtask_status_update_is_visible_to_state_cli(tmp_path: Path) -> None:
    """TASK-095 ST-5: changing the mirrored row updates the gate's subtask status."""
    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    result.main.write_text(
        result.main.read_text(encoding="utf-8").replace("⬜ open", "✅ done"),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [sys.executable, str(PLUGIN / "hooks" / "bugfixer_gate_state.py"), str(result.main), "subtasks"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.count("closed") == 3


def test_discovery_prefers_mirror_main_when_present(tmp_path: Path) -> None:
    """TASK-092 ST-3: discover_ledger returns mirror main.md over the user task file."""
    import importlib.util

    user = _fixture_ledger(tmp_path)
    # Contract pattern must match the fixture name.
    (tmp_path / "bug-fixer.project.md").write_text(
        "Test paths: tests/\nTask/bug file: TASK-*.md\n",
        encoding="utf-8",
    )
    result = mirror.build_mirror(user, project=tmp_path)
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_discover_mirror", hooks / "bugfixer_gate.py"
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    found = gate.discover_ledger(tmp_path)
    assert found == result.main.resolve()


def test_write_to_user_file_refused_when_mirror_exists(tmp_path: Path) -> None:
    """TASK-092 ST-3: Write/StrReplace into the user task is refused once mirrored."""
    import importlib.util

    user = _fixture_ledger(tmp_path)
    result = mirror.build_mirror(user, project=tmp_path)
    hooks = PLUGIN / "hooks"
    if str(hooks) not in sys.path:
        sys.path.insert(0, str(hooks))
    if str(PLUGIN / "lib") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "lib"))
    spec = importlib.util.spec_from_file_location(
        "bugfixer_gate_user_write", hooks / "bugfixer_gate.py"
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    verdict = gate.decide(
        ledger=result.main,
        tool="write",
        args={"path": str(user), "content": user.read_text(encoding="utf-8") + "\nextra\n"},
    )
    assert not verdict.allow
    assert verdict.verdict_of == "mirrored-user-file"
    assert "brief-report" in verdict.reason

