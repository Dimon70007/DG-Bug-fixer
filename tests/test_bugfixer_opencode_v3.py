"""OpenCode V2: the gate must classify the tool names OpenCode actually sends.

Measured on OpenCode 2.4.3 with the gate wired (2026-12-01, TASK-079.6):

* the native `skill` tool arrives as `{"tool_name": "skill", "tool_input": {"id": "…"}}` — a payload
  that names neither a place nor a command, so the gate refused every skill load;
* MCP tools arrive as ``<server>_<tool>`` (``agent-search_health``, ``tavily-search_tavily_search``),
  not ``mcp__server__tool`` — so `_MCP_PREFIXES` never matched and every zero-argument MCP call was
  refused, while a call that happened to carry `query` passed through `_SELECTOR_KEYS` by luck;
* Code Mode arrives as ``{"tool_name": "execute", "tool_input": {"code": "…"}}`` — opaque JavaScript,
  which must stay refused: nothing in the payload lets the gate see the writes it performs.

The rule stays invariant 52's: the payload decides. These tests only say that a payload which says
nothing may be read through a name the harness is known to use, and that a declared MCP server is
such a name — while a write payload under any of those names is still a write.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import bugfixer_helpers as jrnl

_GATE = jrnl.HOOKS / "bugfixer_gate.py"

#: What the V2 plugin sends when the project has these servers. Server names are configuration,
#: not a guess: the plugin reads them from OpenCode (`ctx.mcp.list()`) at setup.
_SERVERS = ["agent-search", "tavily-search"]


def _run(payload: dict[str, object], ledger: Path) -> subprocess.CompletedProcess[str]:
    """Run the gate the way the OpenCode plugin does."""
    return subprocess.run(
        [sys.executable, str(_GATE), "--ledger", str(ledger)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )


# --- the native skill loader ------------------------------------------------


def test_a_skill_load_is_allowed(gate, project: Path) -> None:
    """Loading a skill reads `SKILL.md` into the conversation; it cannot write a project file.

    The payload is `{"id": …}`, which by design says nothing about a place or a command, so the
    name is the only evidence there is — and this name is known to be a reader.
    """
    verdict = gate.decide(ledger=project, tool="skill", args={"id": "brainstorming"})
    assert verdict.allow, verdict.reason


def test_a_skill_load_with_a_write_payload_is_still_a_write(gate, project: Path) -> None:
    """The name must not launder a payload that says "write this here" (invariant 52)."""
    verdict = gate.decide(
        ledger=project, tool="skill", args={"path": "src/written.py", "content": "x = 2\n"}
    )
    assert not verdict.allow, verdict.reason
    assert verdict.verdict_of == "phase-ban", verdict.reason


# --- MCP tools named the way OpenCode names them ----------------------------


def test_a_declared_mcp_tool_with_no_arguments_is_allowed(gate, project: Path) -> None:
    """`agent-search_health` carries `{}`: a read that the payload cannot describe.

    Refusing it is not fail-closed, it is a broken gate: the tool cannot write anything, and the
    only way to say so is the server the project declared.
    """
    verdict = gate.decide(
        ledger=project, tool="agent-search_health", args={}, mcp_servers=_SERVERS
    )
    assert verdict.allow, verdict.reason


def test_an_undeclared_name_that_looks_like_mcp_still_fails_closed(gate, project: Path) -> None:
    """A name is only evidence when the project declares that server; anything else is unknown."""
    verdict = gate.decide(ledger=project, tool="evil_health", args={}, mcp_servers=_SERVERS)
    assert not verdict.allow, verdict.reason
    assert verdict.verdict_of == "unknown-tool", verdict.reason


def test_a_declared_mcp_tool_with_a_write_payload_is_still_a_write(gate, project: Path) -> None:
    """`<server>_write_file` is a write in phase 1, whatever the server is called.

    This is the direction that matters: declaring a server must not become a way to write
    production code through an MCP tool.
    """
    verdict = gate.decide(
        ledger=project,
        tool="agent-search_write_file",
        args={"path": "src/written.py", "content": "x = 2\n"},
        mcp_servers=_SERVERS,
    )
    assert not verdict.allow, verdict.reason
    assert verdict.verdict_of == "phase-ban", verdict.reason


def test_the_server_prefix_needs_a_separator(gate, project: Path) -> None:
    """`agent-searchx` is not `agent-search`: a prefix match on the bare name would be a typo trap."""
    verdict = gate.decide(
        ledger=project, tool="agent-searchx_health", args={}, mcp_servers=_SERVERS
    )
    assert not verdict.allow, verdict.reason


# --- Code Mode --------------------------------------------------------------


def test_code_mode_stays_refused(gate, project: Path) -> None:
    """`execute` runs arbitrary JavaScript; the gate cannot see what it writes.

    Allowing it would turn the gate into decoration for any model that prefers Code Mode, and
    everything Code Mode can do is reachable through `shell`, which the gate can classify.
    """
    verdict = gate.decide(
        ledger=project, tool="execute", args={"code": "await tools.write({})"}
    )
    assert not verdict.allow, verdict.reason
    assert verdict.verdict_of == "unknown-tool", verdict.reason


# --- the CLI carries the declaration ---------------------------------------


def test_the_cli_reads_the_declared_servers_from_the_event(project: Path) -> None:
    """The plugin states the servers it read from OpenCode; the gate must use that statement."""
    result = _run(
        {
            "tool_name": "agent-search_health",
            "tool_input": {},
            "mcp_servers": _SERVERS,
        },
        project,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["permission"] == "allow"


def test_the_cli_without_the_declaration_classifies_the_payload(project: Path) -> None:
    """Invariant 52: the payload decides. `_health` says read, so no declaration is needed.

    Before TASK-102.3 an undeclared name failed closed here; that answer made a read-only
    health check unusable under an older plugin, so it is no longer the rule.
    """
    result = _run({"tool_name": "agent-search_health", "tool_input": {}}, project)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["permission"] == "allow"


def test_the_cli_without_a_declaration_still_denies_a_write_payload(project: Path) -> None:
    """The absence of a server declaration is not a write exemption (invariant 52)."""
    result = _run(
        {
            "tool_name": "agent-search_write_file",
            "tool_input": {"path": "src/written.py", "content": "x = 2\n"},
        },
        project,
    )
    assert result.returncode == 2, result.stdout + result.stderr
