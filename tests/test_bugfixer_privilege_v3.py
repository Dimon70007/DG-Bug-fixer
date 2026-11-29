"""Privilege escalation is refused by the gate (spec §15, invariant 55).

Measured before this rule, 2026-11-29: the gate answered **allow** to `sudo pytest tests/` and to
`pytest tests/ && sudo reboot`, while §15 said the agent never escalates. The only two tests holding
that claim lived in `test_bugfixer_harness.py` and checked the *runner's* own pre-flight check, not
the gate — so the repository's protection against privilege escalation belonged entirely to the
headless path that is being removed (O-3).

Two properties are pinned here, and they pull in opposite directions:

* **the form is refused wherever it appears in the command** — after a separator, after `env`, with
  flags in between — because `sudo` is not a prefix and a rule that only looks at position 0 is
  bypassed by `a && sudo b`;
* **a mention is not an act** — `echo "sudo make install"` and a heredoc body that talks about it are
  untouched, because refusing them is the quoted-span false positive already measured at 96 of 3312
  real commands (invariant 45a).

The ordering test matters as much as the refusal: `sudo cat file` is a read by intent and root by
effect, so the escalation is judged **before** the read/write split.
"""

from __future__ import annotations

from pathlib import Path

import pytest

#: Programs that hand the machine to another user, with a way each one is typically wrapped.
ESCALATIONS: tuple[str, ...] = (
    "sudo pytest tests/",
    "sudo -E pytest tests/",
    "su -c 'pytest tests/'",
    "doas pytest tests/",
    "pkexec pytest tests/",
    "runuser -u root -- pytest tests/",
)

#: The same program after something else, which a prefix match would miss.
WRAPPED: tuple[str, ...] = (
    "env sudo pytest tests/",
    "pytest tests/ && sudo reboot",
    "pytest tests/ | sudo tee out.log",
    "cd /repo; sudo make install",
    "command sudo -v",
    "nohup sudo pytest tests/",
)


@pytest.mark.parametrize("command", ESCALATIONS)
def test_escalation_is_refused(gate, project: Path, command: str) -> None:
    """Every escalation program is refused, and the refusal names it."""
    verdict = gate.decide(ledger=project, tool="shell", args={"command": command})
    assert not verdict.allow, f"{command} was allowed"
    assert verdict.verdict_of == "privilege-escalation", verdict.verdict_of


@pytest.mark.parametrize("command", WRAPPED)
def test_escalation_after_a_separator_or_wrapper_is_refused(
    gate, project: Path, command: str
) -> None:
    """Position is not the rule: `a && sudo b` is the same act as `sudo b`."""
    verdict = gate.decide(ledger=project, tool="shell", args={"command": command})
    assert not verdict.allow, f"{command} was allowed"
    assert verdict.verdict_of == "privilege-escalation", verdict.verdict_of


def test_an_escalated_read_is_refused_before_the_read_write_split(gate, project: Path) -> None:
    """`sudo cat` writes nothing, and is still refused — the rule is the privilege, not the effect.

    A gate that classified first would let this through as a read, which is exactly the hole that
    makes "escalation is forbidden" a sentence rather than a rule.
    """
    verdict = gate.decide(ledger=project, tool="shell", args={"command": "sudo cat /etc/hosts"})
    assert not verdict.allow, "an escalated read was allowed"
    assert verdict.verdict_of == "privilege-escalation", verdict.verdict_of


def test_the_refusal_tells_the_operator_what_to_do(gate, project: Path) -> None:
    """§0: a refusal that cannot be acted on is a wrong answer.

    The step may genuinely need privilege. The agent cannot perform it, so the refusal has to say
    who can — otherwise the agent retries the same command under a different spelling.
    """
    verdict = gate.decide(ledger=project, tool="shell", args={"command": "sudo make install"})
    assert "sudo" in verdict.reason
    assert "yourself" in verdict.reason or "operator" in verdict.reason.lower()


@pytest.mark.parametrize(
    "command",
    (
        'echo "sudo make install"',
        'rg -n "sudo" SKILL.md',
        "pytest tests/",
        "python3 scripts/check.py",
    ),
)
def test_a_mention_or_an_ordinary_command_is_allowed(
    gate, project: Path, command: str
) -> None:
    """The negative half: the rule reads the command, not the word wherever it appears.

    Without this, "refuse escalation" would decay into "refuse the substring", and a session could
    not read a file that documents the prohibition.
    """
    verdict = gate.decide(ledger=project, tool="shell", args={"command": command})
    assert verdict.allow, f"{command}: {verdict.reason}"
