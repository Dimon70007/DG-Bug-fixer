"""TASK-098 ST-4: measurement reachability and test quality (CR-47/50/56/57/58)."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as helpers

_SKILL = helpers.SKILL_DIR
_SCRIPT = _SKILL / "scripts" / "changed_coverage.py"
_VERIFY = _SKILL / "hooks" / "verify_harnesses.py"
_TESTS = _SKILL / "tests"
_SHIPPED_ROOTS = (
    _SKILL / "hooks",
    _SKILL / "bin",
    _SKILL / "scripts",
    _SKILL / "lib",
)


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


def _imports_measurement(path: Path) -> bool:
    """Whether a Python file imports the measurement module."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "bugfixer.measurement" or alias.name.endswith(".measurement"):
                    return True
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in {"bugfixer.measurement", "measurement"}:
                return True
            if module == "bugfixer" and any(alias.name == "measurement" for alias in node.names):
                return True
    return False


def test_measurement_module_is_imported_by_shipped_runtime() -> None:
    """CR-47: measurement controls must run in shipped code, not only in tests."""
    importers: list[str] = []
    for root in _SHIPPED_ROOTS:
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            if path.name == "measurement.py":
                continue
            if "tests" in path.parts:
                continue
            if _imports_measurement(path):
                importers.append(str(path.relative_to(_SKILL)))
    assert importers, (
        "lib/bugfixer/measurement.py is imported by nothing in hooks/bin/scripts/lib "
        "(excluding itself). Controls that exist only in tests do not protect production runs."
    )


def _coverage_report(tmp_path: Path) -> Path:
    """Minimal coverage.json so the script reaches the git step."""
    path = tmp_path / "coverage.json"
    path.write_text(
        json.dumps({"files": {"pkg/mod.py": {"executed_lines": [1], "missing_lines": []}}}),
        encoding="utf-8",
    )
    return path


def _git_repo(tmp_path: Path) -> Path:
    """A tiny git worktree with one committed file."""
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("a = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=tmp_path, capture_output=True, check=True)
    return tmp_path


def _run_coverage(report: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run changed_coverage.py against a stand."""
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--coverage-json", str(report), *args],
        text=True,
        capture_output=True,
        check=False,
        cwd=str(cwd),
    )


def test_bad_git_base_is_not_reported_as_empty_changeset(tmp_path: Path) -> None:
    """CR-50: a bad `--base` must not share the empty-changeset exit/message."""
    repo = _git_repo(tmp_path)
    report = _coverage_report(tmp_path)
    empty = _run_coverage(report, repo, "--paths", "pkg", "--base", "HEAD")
    bad = _run_coverage(report, repo, "--paths", "pkg", "--base", "not-a-real-ref-zzz")
    assert empty.returncode == 2, empty.stderr
    assert "no changed lines" in empty.stderr.lower()
    assert bad.returncode != empty.returncode, (
        f"bad --base exited {bad.returncode} like an empty change set; stderr={bad.stderr!r}"
    )
    assert "no changed lines" not in bad.stderr.lower(), (
        f"bad --base must not pretend the change set is empty: {bad.stderr!r}"
    )


def test_non_git_tree_is_not_reported_as_empty_changeset(tmp_path: Path) -> None:
    """CR-50: outside a git worktree is a refusal, not 'no changed lines'."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("a = 1\n", encoding="utf-8")
    report = _coverage_report(tmp_path)
    result = _run_coverage(report, tmp_path, "--paths", "pkg", "--base", "HEAD")
    assert result.returncode == 2 or result.returncode >= 3, result.stderr
    assert "no changed lines" not in result.stderr.lower(), result.stderr
    assert "git" in result.stderr.lower(), result.stderr


_TAUTOLOGY_RE = re.compile(
    r'assert\s+(?P<q>["\'])(?P<needle>.+?)(?P=q)\s+in\s+'
    r'(?P<var>\w+)\[\s*(?P=var)\.index\(\s*(?P=q)(?P=needle)(?P=q)\s*\)'
)


def test_documentation_tests_do_not_assert_a_substring_found_by_index() -> None:
    """CR-56: `assert X in text[text.index(X):]` cannot fail — it is not a check."""
    hits: list[str] = []
    for path in _TESTS.glob("test_bugfixer_*.py"):
        text = path.read_text(encoding="utf-8")
        for match in _TAUTOLOGY_RE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            hits.append(f"{path.name}:{line}: {match.group(0)}")
    # Also catch `assert "no" in text[text.index("There are no …"):][:N]` where the needle
    # is already inside the indexed phrase.
    soft = re.compile(
        r'assert\s+(?P<q>["\'])(?P<needle>.+?)(?P=q)\s+in\s+'
        r'(?P<var>\w+)\[\s*(?P=var)\.index\(\s*(?P=q)(?P<phrase>.+?)(?P=q)\s*\)[^\]]*\]'
        r'(?:\[:[^\]]*\])?\.lower\(\)'
    )
    for path in _TESTS.glob("test_bugfixer_*.py"):
        text = path.read_text(encoding="utf-8")
        for match in soft.finditer(text):
            if match.group("needle").lower() in match.group("phrase").lower():
                line = text[: match.start()].count("\n") + 1
                hits.append(f"{path.name}:{line}: soft-tautology {match.group(0)[:80]}")
    assert not hits, "tautological documentation asserts remain:\n" + "\n".join(hits)


def test_verifier_verified_count_is_not_a_constant_zero() -> None:
    """CR-57: the summary must count a live verdict, not a label `_classify` never sets."""
    source = _VERIFY.read_text(encoding="utf-8")
    assert 'row.verdict == "verified"' not in source, (
        "verified denies still counts verdict=='verified', which _classify never returns"
    )
    module = _load("st098_st4_verify", _VERIFY)
    # A synthetic classify path must be able to report a non-zero verified/deny cell when the
    # hook actually denies — otherwise the counter is decoration.
    assert hasattr(module, "hook_verdict")
    # The summary string must be derived from a verdict `_classify` can emit.
    classify_source = ast.get_source_segment(source, ast.parse(source).body[-2]) if False else source
    assert "hook-runs" in classify_source
    # Count expression must reference hook-runs (or an alias that classify returns).
    assert re.search(
        r'verified\s*=\s*\[[^\]]+verdict\s*==\s*["\']hook-runs["\']',
        source,
    ) or re.search(
        r'verdict\s*==\s*["\']verified["\'].*hook-runs|return\s+["\']verified["\']',
        source,
        re.S,
    ), "verified denies is not wired to a verdict `_classify` can produce"


def test_live_hook_absence_is_skip_not_silent_pass() -> None:
    """CR-58: missing live hook config must skip or fail, never return as success."""
    path = _TESTS / "test_bugfixer_verify_hook_v3.py"
    text = path.read_text(encoding="utf-8")
    fn = text[text.index("def test_the_live_project_hook_can_be_run") :]
    fn = fn[: fn.index("\ndef ")]
    assert "return  # a clone without" not in fn and "return  #a clone" not in fn, (
        "live-hook test still returns early without pytest.skip — that is a silent pass"
    )
    assert "pytest.skip" in fn, (
        "live-hook test must skip (or assert) when the project hook is absent / unwired"
    )


def test_classify_does_not_relabel_not_automatable_as_hook_runs(tmp_path: Path) -> None:
    """A config with no preToolUse is not a working hook (adjacent to CR-57/58)."""
    module = _load("st098_st4_verify_classify", _VERIFY)
    config = tmp_path / "hooks.json"
    config.write_text(json.dumps({"version": 1, "hooks": {"sessionStart": []}}), encoding="utf-8")
    row = module._classify("cursor", "definitely-missing-binary-xyz", config)
    # Binary missing → not-installed; use a present binary name via which mock is hard —
    # call hook_verdict directly for the relabel claim.
    verdict, _detail = module.hook_verdict(
        config, project=tmp_path, payload=module._DENY_PAYLOAD
    )
    assert verdict == "not-automatable", verdict
    # When wired+installed, _classify must keep that verdict, not force hook-runs.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tool = fake_bin / "cursor-agent"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    import os

    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{fake_bin}{os.pathsep}{old_path}"
    try:
        row = module._classify("cursor", "cursor-agent", config)
    finally:
        os.environ["PATH"] = old_path
    assert row.verdict != "hook-runs", (
        f"_classify relabelled not-automatable as {row.verdict!r}: {row.note}"
    )
    assert row.verdict == "not-automatable", row
