"""TASK-098 ST-5: documentation and release synchronization (CR-52/53/54/55)."""

from __future__ import annotations

import ast
import json
import re

import bugfixer_helpers as helpers

_SKILL = helpers.SKILL_DIR
_README = _SKILL / "README.md"
_SKILL_MD = _SKILL / "SKILL.md"
_PLUGIN = _SKILL / ".cursor-plugin" / "plugin.json"
_PYPROJECT = _SKILL / "pyproject.toml"
_INSTALL = _SKILL / "install.py"
_HOOKS = _SKILL / "hooks"
_REPO = _SKILL.parent.parent
_SPEC = _REPO / "docs" / "bug-fixer-v3-spec.md"


def _readme() -> str:
    return _README.read_text(encoding="utf-8")


def _dict_string_keys(node: ast.AST) -> set[str]:
    """String keys of a dict literal."""
    if not isinstance(node, ast.Dict):
        return set()
    keys: set[str] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def _install_gate_targets() -> set[str]:
    """Targets for which the installer places a gate (hooks and/or plugins)."""
    tree = ast.parse(_INSTALL.read_text(encoding="utf-8"), filename=str(_INSTALL))
    hook_files: set[str] = set()
    project_targets: set[str] = set()
    openclaw: str | None = None
    for node in ast.walk(tree):
        name: str | None = None
        value: ast.AST | None = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    name, value = target.id, node.value
                    break
        if name is None or value is None:
            continue
        if name == "_PROJECT_HOOK_FILES":
            hook_files |= _dict_string_keys(value)
        elif name == "_PROJECT_TARGETS":
            project_targets |= _dict_string_keys(value)
        elif (
            name == "_OPENCLAW_TARGET"
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            openclaw = value.value
    targets = set(project_targets) | set(hook_files)
    if openclaw:
        targets.add(openclaw)
    return targets


def _harness_names_from_readme_table(text: str) -> list[str]:
    """Parse harness names from the 'What each harness gets' markdown table."""
    marker = "### What each harness gets"
    start = text.index(marker)
    chunk = text[start : start + 2500]
    names: list[str] = []
    for line in chunk.splitlines():
        if not line.startswith("|"):
            if names:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells or cells[0] in {"Harness", "---"} or set(cells[0]) <= {"-"}:
            continue
        names.append(cells[0])
    return names


def test_readme_harness_wiring_matches_installer() -> None:
    """CR-52: README harness list must match targets the installer actually wires."""
    text = _readme()
    harnesses = _harness_names_from_readme_table(text)
    assert harnesses, "README harness table not found"
    install_targets = _install_gate_targets()
    readme_keys = {name.lower().replace(" ", "") for name in harnesses}
    # Map display names to install target ids.
    expected = {
        "cursor": "cursor",
        "claudecode": "claude",
        "codex": "codex",
        "opencode": "opencode",
        "openclaw": "openclaw",
    }
    mapped = {expected[key] for key in readme_keys if key in expected}
    assert mapped == install_targets, (
        f"README harnesses {sorted(mapped)} != installer gate targets {sorted(install_targets)}"
    )
    # Wording must not imply five identical hook-file wirings when two are plugins.
    assert "five wirings" not in text.lower() or (
        "hook-file" in text.lower() and "plugin" in text[text.lower().index("five") : text.lower().index("five") + 400].lower()
    ), (
        'README still says "five wirings" without distinguishing hook-file vs plugin wirings'
    )


def test_readme_does_not_document_missing_install_ai_skill() -> None:
    """CR-53: docs must name the real installer; no phantom install_ai_skill.py."""
    text = _readme()
    assert "install_ai_skill.py" not in text, (
        "README documents scripts/common/install_ai_skill.py, which does not exist"
    )
    assert not (_REPO / "scripts" / "common" / "install_ai_skill.py").exists()
    # The live multi-target path is install.py / install.sh, and home must be listed.
    assert "install.py" in text or "./install.sh" in text
    section_start = text.find("### One command for several agents")
    if section_start < 0:
        section_start = text.find("## Install")
    section = text[section_start : section_start + 4500]
    assert re.search(r"\| `?home`? \|", section) or "--target home" in section, (
        "README installer target table/docs omit `home`, which install.py implements"
    )


def _skill_frontmatter_version(text: str) -> str:
    # Front matter nests version under `metadata:`; do not require start-of-line.
    match = re.search(r'version:\s*"([^"]+)"', text)
    assert match, "SKILL.md metadata version missing"
    return match.group(1)


def _pyproject_version(text: str) -> str:
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    assert match, "pyproject.toml version missing"
    return match.group(1)


def _spec_skill_version(text: str) -> str:
    match = re.search(r"skill version is \*\*([^*]+)\*\*", text)
    assert match, "docs/bug-fixer-v3-spec.md skill version sentence missing"
    return match.group(1).strip()


def test_release_version_statements_agree() -> None:
    """CR-54: pyproject, plugin manifest, SKILL, and spec must share one exact version."""
    versions = {
        "pyproject.toml": _pyproject_version(_PYPROJECT.read_text(encoding="utf-8")),
        ".cursor-plugin/plugin.json": json.loads(_PLUGIN.read_text(encoding="utf-8"))["version"],
        "SKILL.md": _skill_frontmatter_version(_SKILL_MD.read_text(encoding="utf-8")),
        "docs/bug-fixer-v3-spec.md": _spec_skill_version(_SPEC.read_text(encoding="utf-8")),
    }
    unique = set(versions.values())
    assert len(unique) == 1, f"version drift across release surfaces: {versions}"
    # Weak startswith("3.") is not enough — pin the shared value is non-empty SemVer-ish.
    shared = next(iter(unique))
    assert re.fullmatch(r"\d+\.\d+\.\d+", shared), f"unexpected version shape: {shared!r}"


def test_docs_do_not_claim_dev_plugin_in_hook_manifests() -> None:
    """CR-55: `--dev-plugin` is a CLI opt-in; installed hook templates must not claim it."""
    readme = _readme()
    skill = _SKILL_MD.read_text(encoding="utf-8")
    banned = (
        "flag in the hook command",
        "flag in the installed hook",
        "hook command carries",
        "hooks.json` carries `--dev-plugin",
    )
    for needle in banned:
        assert needle not in readme.lower() and needle not in skill.lower(), (
            f"docs still claim `{needle}` for --dev-plugin"
        )
    # Templates shipped for install must not bake the bypass in.
    for path in _HOOKS.glob("*.json"):
        body = path.read_text(encoding="utf-8")
        assert "--dev-plugin" not in body, f"{path.name} ships --dev-plugin in the hook command"
    # Docs must still name the CLI form (emergency exit stays real).
    assert "bugfixer gate --dev-plugin" in readme or "`--dev-plugin`" in readme
    assert "bugfixer gate --dev-plugin" in skill or "`--dev-plugin`" in skill
