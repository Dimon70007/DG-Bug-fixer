"""The verifier must test the installed hook, not only the gate (TASK-089 ST-7).

The operator's point of 2026-11-30 05:12: *«гейт у нас работает нативно а фильтрация ждёт апи ключа что ли? это
как раз дефект»*. He is right, and the defect is narrow and real:

`verify_harnesses.py` runs a **self-test of the gate binary** — good, and it needs no key — and then decides each
harness by looking at `shutil.which` and whether a config file exists. It never runs the **hook command the
config actually installs**. So a project whose hook points at a stale copy, a wrong path, or a wrapper that drops
its flags reports `not-automatable`, and the operator reads "unverified" when the only untested part is the
harness's own willingness to honour exit 2.

Two different claims were being merged:

1. **the installed hook denies what the gate denies** — testable here, with no key and no session: feed the
   configured command a payload and check exit 2;
2. **the harness stops the call** — needs a live session, and is what `not-automatable` should mean, alone.

This file holds the first claim: the hook configured in `.cursor/hooks.json` is run with a deny payload, and its
exit code must be 2. A hook that points at a missing script, or one that swallows the exit code, is a **defect the
verifier is supposed to find** — and today it cannot, because it never runs the command.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Final

import bugfixer_helpers as helpers
import pytest

ROOT: Final[Path] = helpers.SKILL_DIR
VERIFY: Final[Path] = ROOT / "hooks" / "verify_harnesses.py"


@pytest.fixture(scope="module")
def verifier():
    """The verifier module under test."""
    return _load()


def _load() -> object:
    """Import the verifier module by path.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("st7_verify", VERIFY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_verifier_runs_the_installed_hook_and_not_only_the_gate() -> None:
    """A hook pointing at nothing must be caught here, not discovered in a live session."""
    module = _load()
    assert hasattr(module, "hook_verdict"), (
        "the verifier has no way to run a configured hook. It reports `not-automatable` for a project whose hook "
        "may be broken, because it only checks that the config file exists"
    )


def test_a_hook_that_points_at_nothing_is_reported_as_broken(tmp_path: Path) -> None:
    """The failure mode the verifier exists for: the config is present, the command behind it is not."""
    module = _load()
    config = tmp_path / "hooks.json"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": '"$CURSOR_PROJECT_DIR/.cursor/skills/bug-fixer/hooks/does-not-exist.sh"',
                            "failClosed": True,
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    verdict, detail = module.hook_verdict(config, project=tmp_path, payload={"tool_name": "Write", "tool_input": {}})
    assert verdict == "hook-broken", (
        f"a hook whose command does not exist was reported {verdict!r}; `not-automatable` here means the verifier "
        "never ran it"
    )
    assert "does-not-exist" in detail


def test_a_hook_that_returns_a_non_contract_code_is_reported_as_broken(tmp_path: Path) -> None:
    """`failClosed` reads exit 2 as deny and 0 as allow; any other code is a hook the harness cannot interpret."""
    module = _load()
    script = tmp_path / "hook.sh"
    script.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    script.chmod(0o755)
    config = tmp_path / "hooks.json"
    config.write_text(
        json.dumps(
            {"version": 1, "hooks": {"preToolUse": [{"command": f'"{script}"', "failClosed": True}]}}
        ),
        encoding="utf-8",
    )
    verdict, detail = module.hook_verdict(config, project=tmp_path, payload={"tool_name": "Write", "tool_input": {}})
    assert verdict == "hook-broken", (
        f"a hook exiting 3 was reported {verdict!r} — the harness reads only 0 and 2, so this is a broken hook"
    )
    assert "3" in detail


def test_the_live_project_hook_can_be_run_and_returns_a_contract_code() -> None:
    """The real config, the real hook, run the way the harness runs it — the case reported `not-automatable`.

    What is asserted is the **contract**, not a particular verdict: whether a given payload is allowed depends on
    the ledger's phase gate, and a project with `Phase gate: off` correctly allows a source write. Calling that
    "swallowed" was this function's first bug, measured on the live project.
    """
    module = _load()
    config = helpers.SKILL_DIR.parents[1] / ".cursor" / "hooks.json"
    if not config.is_file():
        pytest.skip("clone without the project's own hook config — nothing to verify")
    verdict, detail = module.hook_verdict(
        config,
        project=config.parent.parent,
        payload={
            "tool_name": "Write",
            "tool_input": {"path": "src/service.py", "content": "x = 1"},
        },
    )
    if verdict == "not-automatable":
        # Env without preToolUse (hook deliberately off) is not a green pass and not a product
        # regression — skip rather than invent a success (CR-58).
        pytest.skip(f"project hooks.json has no preToolUse to run: {detail}")
    assert verdict in {"hook-runs", "hook-allows-a-deny"}, (
        f"the installed hook was reported {verdict!r} with {detail!r}. `hook-broken` here would mean the running "
        "hook is not the one the config names — which it was, before the plugin was reinstalled. "
        "`hook-allows-a-deny` is a legitimate answer in this repository: its own ledger carries "
        "`Phase gate: off`, so a source write is allowed and the hook correctly says so."
    )
    assert "allow" in detail.lower() or "denied" in detail.lower()


# --- the verifier tells a working hook from a disabled one (TASK-090 CR-1/CR-25) ---
#
# `hook_verdict` returned `hook-ran` for **any** exit code in `{0, 2}`, so a hook that allows everything and a
# hook that denies correctly were the same cell in the operator's matrix. Measured 2026-11-30. It also read
# only `hooks["preToolUse"]` with a flat `entries[0]["command"]`, while `claude.settings.json` and
# `codex.hooks.json` use `PreToolUse` with the command nested under `hooks: [{…}]` — both were reported
# `not-automatable` however healthy the install.


def _config(tmp_path: Path, body: dict) -> Path:
    """Write a harness config to a scratch file.

    Args:
        tmp_path: Per-test directory.
        body: The config to write.

    Returns:
        Its path.
    """
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _flat(command: str) -> dict:
    """A Cursor-shaped config: flat entries, a lowercase key."""
    return {"version": 1, "hooks": {"preToolUse": [{"command": command, "timeout": 5}]}}


def _nested(command: str) -> dict:
    """A Claude Code / Codex shaped config: a capitalised key, the command nested under `hooks`."""
    return {
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 5}]}
            ]
        }
    }


def test_a_hook_that_allows_everything_is_not_reported_as_working(
    tmp_path: Path, verifier
) -> None:
    """Exit 0 on a deny payload is a hook doing nothing, not a hook doing its job."""
    verdict, detail = verifier.hook_verdict(
        _config(tmp_path, _flat("exit 0")), project=tmp_path, payload=verifier._DENY_PAYLOAD
    )
    assert verdict != "hook-ran", detail
    assert verdict == "hook-allows-a-deny", verdict


def test_a_hook_that_denies_the_payload_is_reported_as_working(
    tmp_path: Path, verifier
) -> None:
    """Exit 2 is the contract the harness reads."""
    verdict, detail = verifier.hook_verdict(
        _config(tmp_path, _flat("exit 2")), project=tmp_path, payload=verifier._DENY_PAYLOAD
    )
    assert verdict == "hook-runs", detail


def test_a_nested_hook_shape_is_read_not_skipped(tmp_path: Path, verifier) -> None:
    """`claude.settings.json` and `codex.hooks.json` nest the command; the verifier has to find it."""
    verdict, detail = verifier.hook_verdict(
        _config(tmp_path, _nested("exit 2")), project=tmp_path, payload=verifier._DENY_PAYLOAD
    )
    assert verdict != "not-automatable", detail
    assert verdict == "hook-runs", detail


def test_a_nested_hook_that_allows_is_not_reported_as_working(
    tmp_path: Path, verifier
) -> None:
    """The shape test and the verdict test are independent; both must hold for the nested form too."""
    verdict, detail = verifier.hook_verdict(
        _config(tmp_path, _nested("exit 0")), project=tmp_path, payload=verifier._DENY_PAYLOAD
    )
    assert verdict == "hook-allows-a-deny", detail
