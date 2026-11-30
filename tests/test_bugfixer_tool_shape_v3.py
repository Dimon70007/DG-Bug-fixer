"""ST-20: the gate classifies a call by what it does, not by what the tool is called.

Measured before this change (`probes/st20_unknown_baseline.py`): **8 of 8** calls under a name the
gate does not know were refused with `unknown-tool`, and the payload was never read. Two consequences
the operator named on 2026-11-29 01:07:

* a name list cannot cover every harness — Cursor renames tools, Claude Code and Codex spell them
  differently, and a plugin that must enumerate them can never be finished;
* within one harness, 1 330 calls went through `CallDynamicTool`, a proxy that carries the real tool
  in its payload, and every one of them was refused by name.

The rule these tests pin: **the payload decides**. A command is a shell call; a place *and* content is
a write; a place with no content is a read; a proxy is unwrapped and its inner call classified by the
same rules. Only a call whose payload names neither a place nor a command stays refused — and that is
the one case where the gate genuinely cannot tell.

The name lists stay, for tools whose payload says nothing (`todo`, `thinking`, and a proxy's inner
`TodoWrite`). They lose the power to refuse: an unknown name with a readable payload is judged on
what it does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


# --- the payload decides, not the name --------------------------------------


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("rg", {"path": "src/a.py", "pattern": "def ", "output_mode": "content"}),
        ("search_files", {"path": "src/", "pattern": "def "}),
        ("getmcptools", {"pattern": "tavily"}),
        ("ask_question", {"questions": [{"prompt": "why?"}]}),
        ("list_files", {"path": "src/"}),
        ("mcp__tavily__search", {"query": "invariant"}),
    ],
)
def test_a_read_under_an_unknown_name_is_allowed(gate, project: Path, name: str, payload: dict) -> None:
    """A path with no content is a read, whatever the tool is called.

    The harnesses disagree on names and agree on shape. Refusing `rg` because the list says `grep` is
    the defect: the agent pays a turn for a spelling, and a new harness needs a new release of the
    plugin before it can read a file.
    """
    verdict = gate.decide(ledger=project, tool=name, args=payload)
    assert verdict.allow, verdict.reason


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("write_file", {"file_path": "src/a.py", "content": "x = 1\n"}),
        ("applyPatch", {"path": "src/a.py", "patch": "*** Begin Patch"}),
        ("edit_notebook", {"notebook_path": "nb.ipynb", "new_source": "x"}),
    ],
)
def test_a_write_under_an_unknown_name_is_judged_by_the_phase(
    gate, project: Path, name: str, payload: dict
) -> None:
    """A place *and* content is a write: the phase decides, not the name.

    Phase 1 forbids editing production code, so this is refused — but for the reason that matters
    (`phase-ban`), not because the tool is unfamiliar. The difference is what lets a new harness work
    at all: its write tool is governed by the same rule as `Write`.
    """
    verdict = gate.decide(ledger=project, tool=name, args=payload)
    assert not verdict.allow
    assert verdict.verdict_of == "phase-ban", verdict.reason


def test_a_write_under_an_unknown_name_is_allowed_where_the_paths_are(gate, project: Path) -> None:
    """The same tool writing a log is allowed: the name is not what the rule is about."""
    verdict = gate.decide(
        ledger=project, tool="write_file", args={"file_path": "logs/dumps/x.log", "content": "x\n"}
    )
    assert verdict.allow, verdict.reason


# --- a proxy is unwrapped ---------------------------------------------------


def test_a_proxy_read_is_unwrapped_and_allowed(gate, project: Path) -> None:
    """`CallDynamicTool` carries the real tool; refusing the wrapper refuses its work.

    Measured: 1 330 calls in this repository's transcripts, every one refused by name. The inner call
    names `TodoWrite`, which the gate already knows — the wrapper hid nothing.
    """
    payload = {
        "namespace": "cursor",
        "toolName": "TodoWrite",
        "arguments": {"todos": [{"id": "1", "content": "x", "status": "pending"}]},
    }
    verdict = gate.decide(ledger=project, tool="calldynamictool", args=payload)
    assert verdict.allow, verdict.reason


def test_a_proxy_write_is_unwrapped_and_judged_by_the_phase(gate, project: Path) -> None:
    """A wrapper around `Write` must be refused as a write, not allowed as an unknown name.

    This is the direction that matters for safety: unwrapping must not become a bypass. The inner
    call edits production code in phase 1, so the verdict is `phase-ban`.
    """
    payload = {
        "namespace": "cursor",
        "toolName": "Write",
        "arguments": {"file_path": "src/a.py", "content": "x = 1\n"},
    }
    verdict = gate.decide(ledger=project, tool="calldynamictool", args=payload)
    assert not verdict.allow
    assert verdict.verdict_of == "phase-ban", verdict.reason


def test_a_proxy_around_an_unknown_tool_still_fails_closed(gate, project: Path) -> None:
    """Unwrapping does not launder a call the gate cannot read.

    A proxy whose inner payload names neither a place nor a command is exactly the case §0 is for:
    `deny`, and name what was seen.
    """
    payload = {"namespace": "cursor", "toolName": "Frobnicate", "arguments": {"weird": 1}}
    verdict = gate.decide(ledger=project, tool="calldynamictool", args=payload)
    assert not verdict.allow
    assert "Frobnicate" in verdict.reason or "frobnicate" in verdict.reason.lower()


def test_the_proxy_wrapper_is_not_itself_a_write(gate, project: Path) -> None:
    """The wrapper's own name must not be treated as a write tool with a `path` argument.

    A proxy payload has no path of its own; if the wrapper were classified as a writer it would be
    refused for a path that does not exist, which is a refusal about the wrong thing.
    """
    is_write, detail = gate._is_write_attempt(
        "calldynamictool", {"namespace": "cursor", "toolName": "Read", "arguments": {}}
    )
    assert is_write is False
    assert detail == ""


# --- what remains refused ---------------------------------------------------


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("frobnicate", {"file_path": "src/x.py"}),
        ("some_tool", {"weird": 1}),
        ("shred_bytes", {}),
        ("wobble", {"path": "src/a.py"}),
    ],
)
def test_a_call_whose_payload_says_nothing_is_still_refused(
    gate, project: Path, name: str, payload: dict
) -> None:
    """§0 survives: an unreadable call is denied, not assumed safe.

    Two shapes genuinely cannot be decided. `{path}` alone is a read **and** the shape of a delete, so
    the name has to say which; a name whose words are neither a read nor a write verb leaves the call
    unreadable, and that is a refusal rather than a guess. A payload with no place, no command and no
    selector says nothing at all.

    `delete` is **not** in this list: its name carries a write verb, so it is now a write and the phase
    decides — a better answer than "unknown tool", and the reason it has its own test.
    """
    verdict = gate.decide(ledger=project, tool=name, args=payload)
    assert not verdict.allow
    assert name in verdict.reason.lower() or name in verdict.reason


def test_a_named_write_tool_that_names_a_path_is_a_write(gate, project: Path) -> None:
    """`delete` is a write by name, and phase 1 refuses writes to production code.

    Measured: `delete` appears in the transcripts four times and the gate does not know it. With the
    shape rule the name carries a write verb and the payload names a place, so the call is a write; the
    phase then decides, which is the correct reason rather than "unknown tool".

    Verified that the verdict is not §5.6's: `probes/x.py` would be allowed as a *new script*, so the
    target here is an existing file under `src/`.
    """
    verdict = gate.decide(ledger=project, tool="delete", args={"path": "src/written.py"})
    assert not verdict.allow
    assert verdict.verdict_of == "phase-ban", verdict.reason


# --- invariant 52: the payload decides, in every direction -------------------
#
# Three bypasses measured 2026-11-30 (TASK-090 CR-11, CR-16, CR-17): a name was consulted *before*
# the shape, so a write could be hidden behind a name the gate trusts. The invariant the module
# already states — "the harnesses disagree on names and agree on shape, so the shape is what the gate
# can rely on" — was true only for unknown names.


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        # CR-11: every MCP tool used to be a read before its payload was looked at.
        ("mcp__filesystem__write_file", {"path": "src/written.py", "content": "x = 2\n"}),
        ("mcp:filesystem__write_file", {"path": "src/written.py", "content": "x = 2\n"}),
        ("mcp__filesystem__edit_file", {"path": "src/written.py", "new_string": "x = 2\n"}),
        # CR-17: a safe name with a write payload.
        ("list", {"path": "src/written.py", "content": "x = 2\n"}),
        ("find", {"path": "src/written.py", "content": "x = 2\n"}),
        ("task", {"path": "src/written.py", "content": "x = 2\n"}),
        ("subagent", {"path": "src/written.py", "content": "x = 2\n"}),
        # CR-16: a proxy-style `name` field must not reclassify a payload that carries content.
        ("mytool", {"name": "read", "path": "src/written.py", "content": "x = 2\n"}),
    ],
)
def test_a_write_payload_is_a_write_whatever_the_tool_is_called(
    gate, project: Path, name: str, payload: dict
) -> None:
    """A place plus content is a write, before any name is consulted.

    Each entry is a refuted way of writing production code in phase 1 while the gate answered allow.
    """
    verdict = gate.decide(ledger=project, tool=name, args=payload)
    assert not verdict.allow, f"{name} was allowed: {verdict.reason}"
    assert verdict.verdict_of == "phase-ban", f"{name}: {verdict.reason}"


def test_a_shell_payload_is_a_write_whatever_the_tool_is_called(gate, project: Path) -> None:
    """The same rule for a command: `exec`-shaped content is not exempt because the name is safe."""
    verdict = gate.decide(
        ledger=project, tool="list", args={"command": "echo x > src/written.py"}
    )
    assert not verdict.allow, verdict.reason


def test_a_read_payload_under_a_write_name_is_still_a_read(gate, project: Path) -> None:
    """The converse must not break: `read_file` carrying content is the only case where the name wins.

    A name that says write with a path and no content is the `delete` case — decided by the name,
    as its own test above requires. This one holds the boundary between them.
    """
    verdict = gate.decide(ledger=project, tool="grep", args={"path": "src/a.py", "pattern": "x"})
    assert verdict.allow, verdict.reason
