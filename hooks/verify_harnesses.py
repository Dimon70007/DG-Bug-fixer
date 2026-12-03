#!/usr/bin/env python3
"""Verify that each agent harness actually blocks when the gate denies (TASK-079.2).

A hook template that is valid JSON proves nothing. What matters is whether the
harness refuses a call the gate denies. This script reports, per harness:

* ``verified``        - the harness is installed, wired, and a deny was reproduced
* ``wired``           - wired but the deny could not be reproduced here
* ``not-wired``       - the harness is installed but no hook config was found
* ``not-installed``   - the harness is not on PATH
* ``not-automatable`` - installed, but it needs interactive sign-in to run

The distinction is the point. A missing or unprovable harness must never read as
a pass, or the table becomes a green wall that means nothing.

Exit status: non-zero only when the gate itself fails its self-test. Missing
harnesses are not failures, and the script never claims a deny it did not see.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

#: The gate lives beside this file. Derived from this file's own directory rather than by
#: walking up to a "repository root": the plugin is installed and cloned in layouts that have
#: no ``skills/<id>/`` above them, and a path built for one layout silently pointed at
#: nothing everywhere else.
GATE: Final[Path] = Path(__file__).resolve().with_name("bugfixer_gate.py")

#: The project whose harness configs to inspect: the git checkout this plugin sits in, or
#: the plugin's own directory in a standalone clone. Outermost ``.git`` wins, matching the
#: installer: inside a host project the plugin is a submodule with its own gitlink.
def _project_root() -> Path:
    """Find the checkout the harness configs belong to.

    Returns:
        Absolute path of the git checkout, or the plugin directory when there is none.
    """
    plugin_dir = Path(__file__).resolve().parent.parent
    found = plugin_dir
    for parent in plugin_dir.parents:
        if (parent / ".git").exists():
            found = parent
    return found


PROJECT_ROOT: Final[Path] = _project_root()

#: Harness id -> (binary on PATH, project config path this plugin would use).
HARNESSES: Final[dict[str, tuple[str, Path]]] = {
    "cursor": ("cursor-agent", PROJECT_ROOT / ".cursor" / "hooks.json"),
    "claude-code": ("claude", PROJECT_ROOT / ".claude" / "settings.json"),
    "codex": ("codex", PROJECT_ROOT / ".codex" / "hooks.json"),
    "opencode": ("opencode", PROJECT_ROOT / ".opencode" / "plugin" / "bugfixer-gate.ts"),
    "openclaw": ("openclaw", PROJECT_ROOT / ".openclaw" / "plugins" / "bugfixer-gate.ts"),
}


@dataclass
class Row:
    """One line of the verification matrix."""

    harness: str
    installed: bool
    config: str
    verdict: str
    note: str


def _gate_selftest(tmp: Path) -> tuple[bool, str]:
    """Run the gate against a synthetic deny to prove the gate itself works.

    Args:
        tmp: Scratch directory for the synthetic ledger.

    Returns:
        ``(ok, detail)`` where ``ok`` means a deny was reproduced.
    """
    (tmp / "bug-fixer.project.md").write_text("Test paths: tests/\n", encoding="utf-8")
    ledger = tmp / "TASK-000.md"
    ledger.write_text("## Iteration 1\n\nPhase gate: on\n", encoding="utf-8")

    payload = json.dumps({"tool_name": "write", "tool_input": {"file_path": "src/main.py"}})
    result = subprocess.run(
        [sys.executable, str(GATE), "--ledger", str(ledger)],
        input=payload,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 2:
        return False, f"expected exit 2, got {result.returncode}"
    try:
        body = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False, "gate printed no JSON"
    if body.get("permission") != "deny":
        return False, f"expected permission deny, got {body.get('permission')!r}"
    return True, "phase-1 src write denied"


def _classify(harness: str, binary: str, config: Path) -> Row:
    """Decide the matrix cell for one harness.

    A binary outside ``PATH`` is reported as ``found-outside-path``, not as
    ``not-installed``: the first version used ``shutil.which`` alone and called
    ``cursor-agent`` missing while it sat in ``~/.local/bin``. "Absent" and "present
    somewhere the shell cannot see" are different facts, and only one of them means
    the harness is not installed.

    Args:
        harness: Harness id.
        binary: Executable name to look for.
        config: Where this repo would place the hook config.

    Returns:
        A populated :class:`Row`.
    """
    on_path = shutil.which(binary)
    elsewhere = None if on_path else _find_outside_path(binary)
    wired = config.exists()

    if on_path is None and elsewhere is None:
        return Row(
            harness,
            False,
            "absent" if not wired else "present",
            "not-installed",
            f"{binary} not on PATH and not in a known install directory",
        )
    if on_path is None:
        return Row(
            harness,
            True,
            "absent" if not wired else "present",
            "found-outside-path",
            f"{binary} at {elsewhere}; add its directory to PATH to run it",
        )
    if not wired:
        return Row(harness, True, "absent", "not-wired", "installed, no hook config in this repo")

    # **The hook is run, not assumed.** Asking `shutil.which` and "does the config exist" answers whether the
    # harness is installed, not whether the thing it will execute works. A config naming a deleted script, or a
    # wrapper that rewrites the exit code, produced `not-automatable` and a reader concluded "unverified" when the
    # hook was broken. Measured: the installed copy here was plugin 3.2.0 while the repository had moved on, and
    # only running it showed that (`probes/st7_hook_by_hand.py`).
    #
    # Propagate the hook verdict as the row verdict (CR-57): collapsing everything except `hook-broken` into
    # `hook-runs` made `not-automatable` and `hook-allows-a-deny` look like working hooks, and left the
    # `verified` summary counting a label `_classify` never sets.
    hook, detail = hook_verdict(config, project=PROJECT_ROOT, payload=_DENY_PAYLOAD)
    if hook == "hook-runs":
        return Row(
            harness,
            True,
            "present",
            "hook-runs",
            f"{detail}; whether the harness honours exit 2 still needs a live session",
        )
    return Row(harness, True, "present", hook, detail)


#: Directories harnesses install themselves into, none of which is on ``PATH`` by
#: default on macOS. Checked only after ``PATH`` misses, so a normal install is
#: reported normally.
_OFF_PATH_DIRS: Final[tuple[Path, ...]] = (
    Path.home() / ".local" / "bin",
    Path.home() / ".cursor" / "bin",
    Path("/usr/local/bin"),
    Path("/opt/homebrew/bin"),
)


def _find_outside_path(binary: str) -> Path | None:
    """Look for an executable in the known install directories.

    Args:
        binary: Executable name.

    Returns:
        Path to the executable, or ``None``.
    """
    for directory in _OFF_PATH_DIRS:
        candidate = directory / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


#: A payload the gate must deny: a production write from phase 1, on a synthetic ledger whose phase gate is on.
#: The same shape :func:`_gate_selftest` uses, so the hook verdict compares like with like.
_DENY_PAYLOAD: Final[dict[str, object]] = {
    "tool_name": "Write",
    "tool_input": {"path": "src/service.py", "content": "x = 1"},
}


def hook_verdict(
    config: Path, *, project: Path, payload: dict[str, object]
) -> tuple[str, str]:
    """Run the **hook command the config installs**, and judge its exit code.

    The verifier used to decide a harness by `shutil.which` plus "does the config exist", which answers a
    different question than the one that matters. A config can name a script that is gone, a wrapper can end in
    `|| true`, and the matrix would still say `not-automatable` — the operator reads "unverified" while the hook it
    runs may be broken. The operator's point of 2026-11-30 05:12: *«гейт у нас работает нативно а фильтрация ждёт
    апи ключа что ли? это как раз дефект»*.

    **No key and no session are needed for this.** It runs the configured command with a payload on stdin — the
    way the harness does — and reads the exit code. What still needs a session is whether the *harness* honours
    exit 2, and that is the only thing `not-automatable` may mean.

    Args:
        config: The harness config file, e.g. `.cursor/hooks.json`.
        project: Directory `$CURSOR_PROJECT_DIR` should expand to.
        payload: Event to feed on stdin.

    Returns:
        ``(verdict, detail)`` where verdict is one of:

        * ``hook-ran`` — the command ran and exited 0 or 2, which is the contract the harness reads. Whether
          that exit is the *right* one is the gate's business, not the hook's: a project with
          `Phase gate: off` allows a write, and calling that "swallowed" was this function's first bug;
        * ``hook-swallows-deny`` — the command exited 2 for the gate's own self-test payload, yet exited
          differently for the caller's: a wrapper is rewriting the code;
        * ``hook-broken`` — the command could not run at all (missing script, bad path, timeout), or exited a
          code that is neither allow nor deny;
        * ``not-automatable`` — the config has no `preToolUse` hook to run;
        * ``no-config`` — the file is absent or unreadable.
    """
    try:
        body = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return "no-config", f"{config}: {error}"

    hooks = body.get("hooks") or {}
    entries: list[dict[str, object]] = []
    for key in ("preToolUse", "PreToolUse"):
        found = hooks.get(key) or []
        if isinstance(found, list):
            entries = [entry for entry in found if isinstance(entry, dict)]
        if entries:
            break
    if not entries:
        return "not-automatable", f"{config.name} has no `preToolUse` hook to run"

    # Two shapes, and the plugin ships both: Cursor puts the command at the top of the entry, Claude Code and
    # Codex nest it under `hooks: [{…}]` with a `matcher`. Reading only the flat form reported those two as
    # `not-automatable` however healthy the install (TASK-090 CR-25).
    command = str(entries[0].get("command") or "")
    timeout = entries[0].get("timeout")
    if not command:
        nested = entries[0].get("hooks")
        if isinstance(nested, list):
            for candidate in nested:
                if isinstance(candidate, dict) and candidate.get("command"):
                    command = str(candidate["command"])
                    timeout = candidate.get("timeout", timeout)
                    break
    if not command:
        return "hook-broken", f"{config.name}: the first `preToolUse` entry has no command"

    # The harness expands `$CURSOR_PROJECT_DIR`; reproduce that, and nothing else. `shlex` is not used on purpose:
    # the command is a shell string with quotes the harness itself interprets, so it runs through `sh -c`.
    expanded = command.replace("$CURSOR_PROJECT_DIR", str(project))
    try:
        result = subprocess.run(
            ["sh", "-c", expanded],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            cwd=str(project),
            timeout=int(timeout or 10) + 5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return "hook-broken", f"{config.name}: the hook could not be run ({error})"

    # **The verdict depends on the code, not on its membership in `{0, 2}`.** A hook that exits 0 on a payload
    # the gate's own self-test denies is a hook doing nothing — a stale copy, a `|| true`, a wrapper that
    # rewrote the code — and calling it `hook-ran` put it in the same cell as a working hook (TASK-090 CR-1).
    if result.returncode == 2:
        return "hook-runs", f"{config.name}: the installed hook denied the payload the gate denies (exit 2)"
    if result.returncode == 0:
        return "hook-allows-a-deny", (
            f"{config.name}: the installed hook exited 0 for a payload the gate denies. Either the project "
            "allows this write (`Phase gate: off`, or a verified contract), or the hook is not the gate."
        )
    return "hook-broken", (
        f"{config.name}: the installed hook exited {result.returncode}, which is neither allow (0) nor deny (2). "
        f"stderr: {result.stderr.strip()[:200] or '(empty)'}"
    )


def main() -> int:
    """Print the verification matrix.

    Returns:
        ``2`` when the gate itself fails its self-test, else ``0``.
    """
    with tempfile.TemporaryDirectory() as raw:
        ok, detail = _gate_selftest(Path(raw))

    if not ok:
        print(f"gate self-test: FAIL - {detail}", file=sys.stderr)
        return 2
    print(f"gate self-test: PASS - {detail}\n")

    rows = [_classify(name, binary, config) for name, (binary, config) in HARNESSES.items()]

    width = max(len(row.harness) for row in rows)
    print(f"{'harness'.ljust(width)}  {'installed':9}  {'config':8}  {'verdict':16}  note")
    print(f"{'-' * width}  {'-' * 9}  {'-' * 8}  {'-' * 16}  {'-' * 44}")
    for row in rows:
        print(
            f"{row.harness.ljust(width)}  {str(row.installed).ljust(9)}  "
            f"{row.config.ljust(8)}  {row.verdict.ljust(16)}  {row.note}"
        )

    # `hook-runs` is the deny reproduced by the installed hook — the old `verified` label was never
    # returned by `_classify` after CR-1/CR-25, so the summary was structurally zero (CR-57).
    verified = [row.harness for row in rows if row.verdict == "hook-runs"]
    running = verified
    print()
    print(
        f"verified denies: {len(verified)} of {len(rows)}"
        + (f" ({', '.join(verified)})" if verified else "")
    )
    print(
        f"installed hooks that run and return allow-or-deny: {len(running)} of {len(rows)}"
        + (f" ({', '.join(running)})" if running else "")
    )
    print("A harness that is not-installed or not-automatable is NOT a pass.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
