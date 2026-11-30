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
import shutil
import sys
from pathlib import Path
from typing import Final

import bugfixer_helpers as helpers

ROOT: Final[Path] = helpers.SKILL_DIR
VERIFY: Final[Path] = ROOT / "hooks" / "verify_harnesses.py"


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
        return  # a clone without the project's own hook config: nothing to verify, and not a failure
    verdict, detail = module.hook_verdict(
        config,
        project=config.parent.parent,
        payload={
            "tool_name": "Write",
            "tool_input": {"path": "src/service.py", "content": "x = 1"},
        },
    )
    assert verdict == "hook-ran", (
        f"the installed hook was reported {verdict!r} with {detail!r}. `hook-broken` here would mean the running "
        "hook is not the one the config names — which it was, before the plugin was reinstalled"
    )
    assert "allow-or-deny" in detail
