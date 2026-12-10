#!/usr/bin/env python3
"""Gate that enforces the bug-fixer loop from an agent hook (TASK-079).

An agent harness runs this before a tool call, passing its own event payload on
stdin. The gate decides whether the call is allowed under the bug-fixer rules:

* the iteration cap ``N >= 10`` (counted from the ledger's ``## Iteration N``
  headings, because a hook sees tool calls, not loops);
* no writes once the ledger is ``BLOCKED`` or ``DONE``;
* no writes to non-test files in Phase 1.

Verdict on stdout as JSON, and in the exit code: ``0`` allow, ``2`` deny. Every
adapter maps that pair onto its harness.

The gate fails **closed** for writes when its own state is unreadable, and
**open** when no bug-fixer run is active, because a gate that denies every tool
call in every repository gets uninstalled within a day.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import shlex
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, NoReturn, Sequence

# The hooks directory is not a package: the gate is executed by path from a
# harness, so its own directory must be importable for the sibling scanner.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import bugfixer_journal as journal
import bugfixer_secrets as secrets

# The contract schema lives in ``lib/``, one level up from this module. The gate is executed by
# path from a harness, so ``lib`` has to be importable explicitly; reading the marker's meaning
# from the same module that writes it is what keeps the two in step.
_LIB = _HERE.parent / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from bugfixer import active_ledger as active_ledger_module  # noqa: E402
from bugfixer import contract as contract_module  # noqa: E402
from bugfixer import ledger_texts as texts_module  # noqa: E402
from bugfixer.ledger_texts import (  # noqa: E402
    INLINE_LABEL,
    Fragment,
    LedgerTexts,
    NoOpenSubtaskError,
)

#: Exit codes shared with every adapter.
EXIT_ALLOW: Final[int] = 0
EXIT_DENY: Final[int] = 2


def _cli_path() -> str:
    """Absolute path of the plugin's single entry point.

    Refusals name the command the agent should run next, and the agent's working directory is the
    project — so a bare `bugfixer` is only correct when the plugin's `bin/` happens to be on
    `PATH`, which a plugin install does not guarantee. The path is derived from this file, not from
    the environment, so the same message is right on every machine.

    Returns:
        Absolute path to ``bin/bugfixer`` inside this plugin tree.
    """
    return str(Path(__file__).resolve().parents[1] / "bin" / "bugfixer")


#: Probes that reached a code change (``Attempt <k> consumed``).
MAX_ATTEMPTS: Final[int] = 10

#: Re-runs of one hypothesis (``Recheck H<n> #<k>``).
MAX_RECHECKS: Final[int] = 5

#: Hypotheses per task — equal to :data:`MAX_ATTEMPTS`: each probe costs a code change.
MAX_HYPOTHESES: Final[int] = 10

#: Marker-line prefix: list/quote/emphasis marks, but deliberately **not** ``|``,
#: so a table row cannot satisfy a marker (invariant 17b).
_PREFIX: Final[str] = r"^[ \t>*_-]{0,8}"

#: ``Attempt <k> consumed`` — one probe that reached a code change.
_ATTEMPT_RE: Final[re.Pattern[str]] = re.compile(_PREFIX + r"Attempt\s+(\d+)\s+consumed\b", re.MULTILINE)

#: ``Recheck H<n> #<k>`` — one re-run of a broken target test.
_RECHECK_RE: Final[re.Pattern[str]] = re.compile(_PREFIX + r"Recheck\s+(H\d+)\s+#(\d+)\b", re.MULTILINE)

#: Counter reset. Only the operator may write it, and the reason is mandatory.
#:
#: The reason has to be a **reason**, not the wrapper: `(by operator)` alone, a `<reason>` placeholder, or a
#: ledger quoting the rule as an illustration all used to authorise a reset, because the pattern accepted
#: anything between the parentheses — including nothing (TASK-090 CR-24, measured 2026-11-30). The attempt
#: cap is what stops a run from looping, so a reset an agent can write is a cap an agent can lift.
#:
#: What the reason must be: at least twelve characters after the separator, none of them `<` or `>`. That is
#: a length, not a signature — the gate cannot tell who typed a line. What it does reject is every form a
#: reader copies from the documentation, which is the way a rule gets satisfied by its own description.
_COUNTER_RESET_RE: Final[re.Pattern[str]] = re.compile(
    _PREFIX + r"Counter reset:\s*A\s*->\s*0\s*\(by operator:[ \t]*[^)<>]{12,}\)", re.MULTILINE
)

#: Any counter-reset line, to catch a reset that failed the strict form above.
_COUNTER_RESET_ANY_RE: Final[re.Pattern[str]] = re.compile(_PREFIX + r"Counter reset:", re.MULTILINE)

#: ``### H<n> — assertion`` — en dash, as everywhere in the project.
_HYPOTHESIS_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^###\s+(H\d+)\s+—\s+(.+)$", re.MULTILINE)

#: ``### F<n> — title``.
_RECORD_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^###\s+(F\d+)\s+—\s+(.+)$", re.MULTILINE)

#: ``Working on: H<n>`` — the active-hypothesis pointer.
_WORKING_ON_RE: Final[re.Pattern[str]] = re.compile(_PREFIX + r"Working on:\s*(H\d+)\s*$", re.MULTILINE)

#: Start of any level-2/3 heading, used to bound a block's body.
_BLOCK_END_RE: Final[re.Pattern[str]] = re.compile(r"^#{2,3}\s", re.MULTILINE)

#: A ``| Field | Value |`` row inside a block table.
_TABLE_ROW_RE: Final[re.Pattern[str]] = re.compile(r"^\|\s*([^|]+?)\s*\|\s*(.*?)\s*\|\s*$", re.MULTILINE)

#: A ``#### Records`` bullet: ``- F3 → REFUTED``.
_RECORD_LINK_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t]*[-*][ \t]+(F\d+)[ \t]*→[ \t]*([A-Z][A-Z ]*)[ \t]*(?:—[ \t]*(.*))?$", re.MULTILINE
)

#: Table-form attempt, e.g. ``| Attempt | 3 consumed |`` — a format error, not a marker.
#:
#: **The subject must be the row's first cell.** The earlier pattern was `^\|.*\bAttempt\b.*\bconsumed\b`, which
#: matched *any* table line mentioning both words — so a ledger documenting the rule refused every write in the
#: project. Measured before the fix (`probes/st7_table_form_false_positive.py`): six files flagged, **zero** of them
#: carrying a real record-form row; all nine matches were prose, one of them in a sub-file of the live task.
_TABLE_ATTEMPT_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|\s*\**Attempt\**\s*\|[^|\n]*\bconsumed\b", re.MULTILINE
)

#: Table-form recheck, e.g. ``| Recheck | H1 #1 |``. Same rule: the row's subject, not a mention.
_TABLE_RECHECK_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|\s*\**Recheck\**\s*\|[^|\n]*#\d+", re.MULTILINE
)

#: Reasons `BLOCKED` may carry (spec §9). A closed list, so `Причина: because` is not a reason.
BLOCKED_REASONS: Final[tuple[str, ...]] = (
    "no-reproduction",
    "baseline-wrong",
    "metrics-conflict",
    "contradictory-proof",
    "operator-needed",
)

#: ``Причина: <value>`` — the field that makes `BLOCKED` actionable.
_BLOCKED_REASON_RE: Final[re.Pattern[str]] = re.compile(
    _PREFIX + r"Причина:[ \t]*([^\n]*)", re.MULTILINE
)

#: ``Логи: <path or lines>`` — the other half of `BLOCKED`.
_LOGS_RE: Final[re.Pattern[str]] = re.compile(_PREFIX + r"Логи:[ \t]*(\S[^\n]*)", re.MULTILINE)

#: The ``## Report`` section (invariant 19). The spec's marker table writes it as
#: ``## Report (§7 fields)``, so a parenthetical suffix is allowed: the heading name is what
#: matters, and an agent transcribing the table must not be refused for the annotation.
#: Em-dash / en-dash / hyphen qualifiers (`## Report — ST-1, 2026-11-30`) are the shape
#: TASK-090 wrote ten times; a parenthetical suffix remains allowed (CR-33a / TASK-091 ST-6).
_REPORT_RE: Final[re.Pattern[str]] = re.compile(
    r"^##[ \t]+Report(?:[ \t]*\([^)]*\)|[ \t]+[—–\-].*)?[ \t]*$",
    re.MULTILINE,
)

#: The ``## Remaining`` section (invariant 28). The spec's marker table writes it as
#: ``## Remaining: <list>``, where ``<list>`` is the placeholder for the handover list;
#: a heading carrying that placeholder, or a parenthetical, is still the section.
_REMAINING_RE: Final[re.Pattern[str]] = re.compile(
    r"^##[ \t]+Remaining(?:[ \t]*:[^\n]*|[ \t]*\([^)]*\))?[ \t]*$", re.MULTILINE
)

#: One item under ``## Remaining``: a bullet, a numbered item, or a table row. §9 asks each
#: item to state what is left, why, how it is verified and who closes it — a shape that a
#: table carries as well as a list, and this repository's own PARTIAL ledger uses a table.
_REMAINING_ITEM_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+\S|\d+[.)][ \t]+\S|\|[^|\n]+\|)", re.MULTILINE
)

#: A table header rule (``|---|---|``) is structure, not an item: it must not satisfy the
#: "the remainder lists something" check on its own.
_REMAINING_TABLE_RULE_RE: Final[re.Pattern[str]] = re.compile(r"^[ \t]*\|[\s:|-]+\|[ \t]*$")

#: The task block: everything from ``## Task`` to the next level-2 heading.
_TASK_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    r"^##[ \t]+Task[ \t]*$(.*?)(?=^##[ \t]|\Z)", re.MULTILINE | re.DOTALL
)

#: Fingerprint length for the task block. Short on purpose: it detects a rewrite,
#: it is not a security boundary, and a long hex string invites copy-paste fixes.
_TASK_FINGERPRINT_CHARS: Final[int] = 16

#: Ledger heading that only 2.x wrote. ``Iteration`` was the pass marker; 3.0 records
#: the pass in ``| Iteration | <n> |`` of a block instead.
_LEGACY_ITERATION_RE: Final[re.Pattern[str]] = re.compile(
    r"^#{1,4}\s*Iteration\s+\d+\b", re.MULTILINE
)

#: The 2.x finding header. 3.0 numbers records the same way, so this alone proves nothing.
_LEGACY_FINDING_RE: Final[re.Pattern[str]] = re.compile(r"^#{1,4}\s*F\d+\b", re.MULTILINE)

#: Verdicts a ``#### Records`` bullet may carry. ``PARTIALLY``/``DEGRADED`` keep the
#: hypothesis unchecked: it is deepened, not retired (§5.1).
_UNCHECKED_VERDICTS: Final[frozenset[str]] = frozenset({"PROPOSED", "PARTIALLY", "DEGRADED"})

#: Shell constructs that write to disk. Deliberately conservative: a false deny
#: is noisy, a false allow is a silent bypass.
#:
#: A redirection into a *device* is excluded, because it is how every command silences itself:
#: `pytest -q 2>/dev/null` writes no file. Measured defect (2026-11-27): that command was
#: classified as a production write and refused in phase 1 — the phase whose whole job is to run
#: the suite and record a baseline. The discard targets are `/dev/null`, `/dev/zero`, `/dev/std*`
#: and a closing `>&-`; anything else after `>` or `>>` is still a write.
_DISCARD_TARGET_RE: Final[str] = r"/dev/(?:null|zero|std(?:in|out|err))\b|[>&]-"

#: Reading-only invocations of the archivers, limited to the unambiguous long flags. A bare
#: `tar tzf` cluster is not distinguished: treating a listing as a write is a false deny, which
#: is noisy but safe; treating a write as a listing is a bypass, which is not. Only long flags
#: are excluded, because `--list`/`--version` cannot be confused with `xf`/`czf`.
_ARCHIVE_READ_FLAGS: Final[str] = r"(?!-{1,2}(?:--list|--version|--help|--usage)\b)"

#: `git stash` is a namespace, not a verb. `list` and `show` read the stash; every other
#: subcommand moves or deletes entries, and an unknown one stays a write — the same asymmetry as
#: the archive flags above, for the same reason. Measured 2026-11-28 (TASK-086 R3): a line made of
#: `git status …; git stash list | head -3` was refused as a code edit in phase 1, which is the
#: only class of refusal where the gate is demonstrably wrong rather than merely noisy.
_STASH_READ: Final[str] = r"(?!\s+(?:list|show)\b)"

_WRITE_COMMAND_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    rf"tar\s+{_ARCHIVE_READ_FLAGS}|unzip\s+(?!-l\b)|cpio\s+(?!-t\b)|rsync|scp|"
    r"rm|mv|cp|install|tee|touch|mkdir|rmdir|truncate|sed\s+-i[^\s]*|perl\s+-i[^\s]*|"
    rf"dd\s+of=|chmod|chown|ln\s+-s|git\s+(?:apply|checkout|restore|reset|commit)|git\s+stash{_STASH_READ}"
    r")\b"
    rf"|>>?\s*(?!(?:{_DISCARD_TARGET_RE}))[^&|\s]"
)

_VERB_WRITE_COMMAND_RE: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"(?:^|[;&|]\s*)(?:poetry\s+run\s+)?find\b[^\n;&|]*\s-delete\b"),
    re.compile(r"(?:^|[;&|]\s*)git\s+clean\b"),
    re.compile(r"(?:^|[;&|]\s*)dd\b[^\n;&|]*\bof=[^\s;&|]+"),
    re.compile(
        r"(?:^|[;&|]\s*)xargs\b[^\n;&|]*\b(?:touch|rm|mv|cp|install|mkdir|rmdir|truncate|tee|chmod|chown|ln)\b"
    ),
)

#: Programs whose quoted argument is a command line of its own: `bash -c '…'`, `python3 -c
#: '…'`. The quotes belong to the shell, but their contents are executed, so the text inside
#: them is syntax and must be scanned. Matched on the basename, because a real session runs
#: `.venv/bin/python` and `/usr/bin/python3` far more often than a bare `python3` (measured:
#: 85 of 169 interpreter calls in one session name a path).
_INTERPRETER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+|env\s+)*"
    r"(?:[^\s;&|]*/)?(?:bash|sh|zsh|dash|ksh|python[0-9.]*|perl|ruby|node)\b"
    r"(?:[^\s;&|]*\s)*?(?:^|\s)-[a-z]*c\b"
)

#: A quoted span, single or double, with escapes inside double quotes honoured.
_QUOTED_SPAN_RE: Final[re.Pattern[str]] = re.compile(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"")

#: `<<'X'` or `<<-X`: a heredoc whose body is fed to whatever the segment runs.
_HEREDOC_RE: Final[re.Pattern[str]] = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")

#: Interpreter names whose heredoc body is executed as a program.
_HEREDOC_EXECUTORS: Final[frozenset[str]] = frozenset(
    {"python", "python3", "bash", "sh", "zsh", "ksh", "perl", "ruby", "node"}
)


def _syntax_only(command: str) -> str:
    """The command with quoted spans blanked out.
    Shell metacharacters inside quotes are text, not syntax: `grep "a|mkdir"` searches for
    five characters, it does not pipe into `mkdir`. Scanning the raw string classified that
    as a production write — measured at 96 false refusals in 3312 real commands (2.9%), all
    of them read-only (TASK-086 F12/F22).

    Args:
        command: Raw command line.

    Returns:
        The same string with every quoted span replaced by spaces. Length and offsets are
        preserved, so callers can still slice the original by a match position.
    """
    return _QUOTED_SPAN_RE.sub(lambda match: " " * len(match.group(0)), command)


def _redirect_destinations(command: str) -> list[str]:
    """Paths this command line redirects into, quoted or not.

    A redirection operator is syntax wherever it stands, but the word after it is an ordinary shell
    word and may be quoted: `echo x > "src/main.py"` and `echo x > src/main.py` are the same write.
    :func:`_syntax_only` alone cannot see the first, because it blanks the quoted span and leaves the
    operator with nothing to match — measured 2026-11-30 (TASK-090 CR-12), a production write classified
    as a read in phase 1.

    The one case that must **not** count is an operator inside quotes, `grep "a > b" file`: that `>` is a
    character the search looks for, not a redirection. Each operator is therefore kept only when the
    quote state at its index is `None`, which is what :func:`_quote_states` reports.

    Args:
        command: Raw command line.

    Returns:
        The text of every redirected-to word, in order. Empty when the command redirects nowhere.
    """
    states = _quote_states(command)
    found: list[str] = []
    for match in re.finditer(r">>?", command):
        index = match.start()
        if index >= len(states) or states[index] is not None:
            # Inside a quoted span: a character, not an operator.
            continue
        tail = command[match.end() :]
        word = _QUOTED_SPAN_RE.match(tail.lstrip()) or re.match(r"([^&|\s;]+)", tail.lstrip())
        if word is None:
            continue
        text = word.group(1) if word.lastindex and word.lastindex >= 1 else ""
        candidate = text or word.group(0)
        if re.match(rf"(?:{_DISCARD_TARGET_RE})", candidate):
            # `2>/dev/null` is how every command silences itself; it is not a file the ban is about.
            continue
        found.append(candidate.strip("\"'"))
    return found


def _quote_states(command: str) -> list[str | None]:
    """The quote context of every character: ``None``, ``'"'`` or ``"'"``.

    A single pass, so a `>` at index *n* can be judged by the state at *n* alone. Escapes inside double
    quotes are honoured, matching :data:`_QUOTED_SPAN_RE`.

    Args:
        command: Raw command line.

    Returns:
        One entry per character; ``None`` when the character is outside any quoted span.
    """
    states: list[str | None] = []
    quote: str | None = None
    escaped = False
    for character in command:
        if quote is None:
            if character in {'"', "'"}:
                quote = character
            states.append(None)
            continue
        if escaped:
            escaped = False
        elif character == "\\" and quote == '"':
            escaped = True
        elif character == quote:
            quote = None
        states.append(character)
    return states


def _executed_quoted_spans(command: str) -> list[str]:
    """Quoted arguments that are themselves command lines.

    `bash -c 'echo hi > f.txt'` writes a file, even though the `>` sits inside quotes: the
    quotes are the shell's way of passing one argument, and the content of that argument is
    executed. Blanking quotes without this step would open a bypass for every nested call.

    Args:
        command: Raw command line.

    Returns:
        The contents of each `-c` argument, in command order.
    """
    spans: list[str] = []
    for match in _INTERPRETER_RE.finditer(command):
        # The argument follows the `-c` flag; find the next quoted span after the match end.
        tail = command[match.end() :]
        quoted = _QUOTED_SPAN_RE.match(tail.lstrip()) if tail.strip() else None
        if quoted is not None:
            spans.append(quoted.group(1) if quoted.group(1) is not None else quoted.group(2))
    return spans


def _heredoc_bodies_are_executed(command: str) -> bool:
    """Whether a heredoc body is fed to an interpreter, so the body is a program.

    `python3 - <<'PY' … PY` and `bash <<'SH' … SH` run the body. A heredoc into `cat` is
    data. Measured: this gate used to treat a heredoc into an interpreter as a read, so a
    script that writes files passed the phase ban (TASK-086 F23).

    The interpreter may sit inside a loop — `for f in …; do python3 - "$f" <<'PY' … PY; done`
    — so the check is on the whole command, not on a single segment: searching only the
    segments split on `;` looked at `do python3 …` as one word and missed it.

    Args:
        command: Raw command line.

    Returns:
        ``True`` when an interpreter is invoked anywhere in the command and a heredoc is
        present.
    """
    if not _HEREDOC_RE.search(command):
        return False
    for match in re.finditer(r"(?:[^\s;&|]*/)?([a-z0-9_.-]+)", _syntax_only(command)):
        if match.group(1) in _HEREDOC_EXECUTORS:
            return True
    return False


def _heredoc_body_summary(lines: list[str]) -> str:
    """The one-line stand-in for a heredoc body.

    A body is data, not a call: a 10 MB file passed to a command says nothing about *what* was
    invoked, while a journal is meant to answer exactly that. The call line stays verbatim and
    the body becomes a size — enough to tell a one-line stub from a whole source file, without
    turning the journal into a copy of the data (TASK-086 ST-10).

    Args:
        lines: Body lines, delimiters excluded.

    Returns:
        ``[body: N lines, M bytes]``. The size counts the trailing newline heredoc hands to the
        command, so it equals what the command receives; the count is UTF-8, not characters.
    """
    text = "".join(f"{line}\n" for line in lines)
    return f"[body: {len(lines)} lines, {len(text.encode('utf-8'))} bytes]"


def _heredoc_delimiter(line: str) -> tuple[str, bool] | None:
    """The heredoc opened on a line of the call part, if there is one.

    `<<` inside quotes is text, not an operator: `grep "x << y"` searches for a string. The
    delimiter name, on the other hand, is usually quoted (`<<'EOF'`), so the operator is found in
    the raw line and then rejected when its position falls inside a quoted span.

    Args:
        line: One line of the command.

    Returns:
        ``(terminator, strips_tabs)`` for `<<NAME` / `<<-NAME`, or ``None``. ``strips_tabs``
        follows the `<<-` form, where the terminator may be indented.
    """
    for match in _HEREDOC_RE.finditer(line):
        quoted_spans = [
            (span.start(), span.end()) for span in _QUOTED_SPAN_RE.finditer(line)
        ]
        if any(start <= match.start() < end for start, end in quoted_spans):
            continue
        return match.group(2), match.group(0).startswith("<<-")
    return None


def _command_without_heredoc_bodies(command: str) -> str:
    """The command with every heredoc body replaced by its size summary.

    The delimiter lines stay: they say a heredoc is there and what it was called, which is part
    of the call. Only the text between them is a payload.

    A heredoc whose terminator never arrives is left alone rather than guessed at: an unclosed
    body is not a shape the journal can describe honestly, and truncating it would be the same
    silent answer this rule removes.

    Args:
        command: Raw command line.

    Returns:
        The command line with bodies summarised, or unchanged when it carries none.
    """
    lines = command.split("\n")
    if len(lines) == 1:
        return command
    rebuilt: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        rebuilt.append(line)
        index += 1
        # One heredoc per line of the call part: `cat <<A <<B` is rare, and two passes would need
        # ordering the gate has no reason to model.
        opener = _heredoc_delimiter(line)
        if opener is None:
            continue
        terminator, strips_tabs = opener
        body: list[str] = []
        while index < len(lines):
            candidate = lines[index].lstrip("\t") if strips_tabs else lines[index]
            if candidate == terminator:
                break
            body.append(lines[index])
            index += 1
        if index >= len(lines):
            # Unterminated: the rest was never a body, so put it back and stop summarising.
            rebuilt.extend(body)
            break
        rebuilt.append(_heredoc_body_summary(body))
        rebuilt.append(lines[index])
        index += 1
    return "\n".join(rebuilt)


#: Programs that run another program, so the interpreter is not the first token of the segment:
#: `poetry run python -c …`, `uv run python -c …`, `env python -c …`. Measured (TASK-086 ST-11):
#: 26 real commands in this repository spell it with `poetry run`, and the gate missed every one.
_WRAPPER_RUNNERS: Final[str] = (
    r"(?:sudo|env|poetry\s+run|uv\s+run|time|nice|nohup|exec|command|xargs)\s+"
)

#: Shell commands that set up the environment, matched as whole forms.
#:
#: The window exists so the environment can be prepared during Phase 0a (invariant 37, §5.6), and
#: the operator's ruling of 2026-11-28 14:20 sets its scope: **everywhere environment setup is
#: allowed, installing a dependency is allowed too.** They are one act — `poetry add x` and a
#: hand-edited `pyproject.toml` change the same file — so a window that opened only the linter
#: would be inconsistent with the manifest edit it already permitted.
#:
#: It still lists what is **allowed** rather than what is refused. `poetry run` is 457 of the 472
#: package-manager segments in this repository's transcripts; a "block package managers" rule would
#: break the main way a script is started.
_ENV_SETUP_WINDOW_RE: Final[tuple[re.Pattern[str], ...]] = (
    # Installing dependencies. Any package, any group: that is the ruling.
    re.compile(r"^poetry add\b[^;&|]*$"),
    re.compile(r"^poetry install\b[^;&|]*$"),
    re.compile(r"^poetry lock(?:\s+--no-update)?$"),
    re.compile(r"^(?:python[0-9.]* -m )?pip[0-9.]* install\b[^;&|]*$"),
    # Checking with the linter, which §5.6 requires before a script runs.
    re.compile(r"^(?:python[0-9.]* -m )?ruff --version$"),
    re.compile(r"^ruff check [^\s;&|]+$"),
    re.compile(r"^shellcheck --version$"),
    re.compile(r"^shellcheck [^\s;&|]+$"),
)

#: Files whose content configures the environment. `pyproject.toml` counts only when the write
#: carries a tool table — a dependency list or a linter table — rather than being an arbitrary
#: edit to the file.
_ENV_CONFIG_FILES: Final[frozenset[str]] = frozenset({"ruff.toml", ".ruff.toml"})

#: Tool tables in `pyproject.toml` that count as environment configuration.
_ENV_CONFIG_TABLES: Final[tuple[str, ...]] = ("[tool.ruff", "[tool.poetry")

def _is_env_setup_window(tool: str, args: dict[str, Any]) -> bool:
    """Whether this call is environment setup the init phase may perform (invariant 37, §5.6).

    Two kinds:

    * a **command** that installs a dependency, locks, or runs the linter check, matched as a whole
      form — one command, no chaining, no `sudo`;
    * a **write** of environment configuration — `ruff.toml`, or a `pyproject.toml` whose new
      content carries a tool table.

    The scope is the operator's ruling: where environment setup is allowed, installing a
    dependency is allowed. Narrowing this to the linter alone was inconsistent with the permitted
    `pyproject.toml` edit, which changes the same file by the same amount.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.

    Returns:
        ``True`` when the call is part of environment setup.
    """
    if tool in _SHELL_TOOLS:
        command = _shell_command(args).strip()
        if not command or "\n" in command:
            # A multi-line command is not one of these forms; refusing to parse it keeps the
            # window from covering `poetry add x\nrm -rf src`.
            return False
        return any(pattern.match(command) for pattern in _ENV_SETUP_WINDOW_RE)

    path = _target_path(args)
    if not path:
        return False
    name = Path(path).name
    if name in _ENV_CONFIG_FILES:
        return True
    if name == "pyproject.toml":
        content = args.get("content") or args.get("new_string") or args.get("newStr") or ""
        return isinstance(content, str) and any(
            table in content for table in _ENV_CONFIG_TABLES
        )
    return False


def _is_inline_script(command: str) -> bool:
    """Whether the command carries its program in the command line (§5.6, invariant 51).

    Two forms, both refused regardless of what the body does:

    * a heredoc fed to an interpreter — `python3 - <<'PY' … PY`;
    * a `-c` argument — `python3 -c "…"`, `bash -c '…'`, and the same behind a wrapper such as
      `poetry run` or `env`.

    The content is deliberately not examined: the gate cannot read a program, so "this `-c` only
    prints" is a claim it cannot check. Saying so is honest; guessing would be the defect.
    `python3 script.py` is a call to a file and is not refused — that is the required form.

    The wrapper form is checked here rather than by extending `_INTERPRETER_RE`: that pattern
    also decides what counts as a *write* (§5.5), and widening it there would change the
    classification of every shell call — a different rule with its own evidence.

    Args:
        command: Raw command line.

    Returns:
        ``True`` when the command inlines its program.
    """
    if _heredoc_bodies_are_executed(command) or _executed_quoted_spans(command):
        return True
    for line in command.splitlines():
        for match in re.finditer(
            rf"(?:{_WRAPPER_RUNNERS})?(?:[^\s;&|]*/)?"
            r"(?:bash|sh|zsh|dash|ksh|python[0-9.]*|perl|ruby|node)\b",
            line,
        ):
            for token in line[match.end() :].split():
                stripped = token.strip("\"'")
                if not stripped.startswith("-"):
                    break
                if "c" in stripped.lstrip("-"):
                    return True
    return False


def _is_new_script_target(target: str, ledger: Path) -> bool:
    """Whether a write creates a script in a place the ban's exit names (§5.6).

    A *new* file under `scripts/` or `probes/` is the alternative to an inline command, so it is
    allowed in every phase. An **existing** file there is a shipped tool — in this repository
    `scripts/linux/*.py` is tracked and driven by the Makefile — and editing it is a code change,
    judged by the phase like any other. Existence is the boundary because it is checkable
    without reading git (§12).

    Args:
        target: Path from the write.
        ledger: Ledger being enforced.

    Returns:
        ``True`` when the target is a script file that does not exist yet.
    """
    cleaned = target.strip().strip("\"'`")
    if not cleaned:
        return False
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = _project_of(ledger) / candidate
    resolved = _normalized(candidate)
    root = _project_of(ledger)
    if not any(resolved == root / name or root / name in resolved.parents
               for name in ("scripts", "probes")):
        return False
    return not resolved.exists()


def _inline_script_refusal() -> str:
    """The refusal for an inline script, with the exit spelled out (invariant 51).

    A ban with no exit is a wall, and a wall sends the agent back to the same heredoc with a
    different quoting trick. So the text names the file, the linter check and the order, and it
    says plainly that the answer does not change with the phase.

    Returns:
        The refusal message, shared by both places that refuse this form.
    """
    return (
        "inline scripts are refused in every phase: the gate does not read the program, so it "
        "cannot tell `print('a > b')` from `open('f','w')`, and a guess either way is wrong. "
        "This is not a phase rule — the same command is refused in phase 4.\n\n"
        "Write the script to a file, check it, then run it by name:\n"
        "  scripts/<name>.py                          (or probes/<name>.py for a one-off)\n"
        "  ruff --version                             (missing? poetry add --group dev ruff, "
        "or python3 -m pip install ruff)\n"
        "  python3 -m py_compile scripts/<name>.py    (or ruff check; for *.sh: shellcheck, "
        "or bash -n)\n"
        "  python3 scripts/<name>.py\n\n"
        "A NEW file under scripts/ or probes/ may be written in any phase; editing an existing "
        "script is a code change, judged by the phase (invariants 47, 51; spec §5.6)."
    )


#: Package managers and the verbs that write the manifest or the lockfile (F29).
#:
#: The gate classified none of these as a write, so `poetry add requests` passed in every phase and
#: a lockfile could be rewritten with no hypothesis (measured: 12 mutating segments in 601, 0 seen
#: as writes). The rule is on the (program, verb) pair, not on the program name, because
#: `poetry run` is the main way to start a script here — 457 of 472 reading segments.
#:
#: `--dry-run` makes an install a read. Poetry documents it for `install`/`add`/`remove`/`update`
#: (checked against python-poetry.org/docs/cli on 2026-11-28, since poetry is not installed on this
#: machine); `lock` has no dry-run, and `--no-update` still rewrites the lockfile.
_MANAGER_WRITES: Final[tuple[tuple[re.Pattern[str], frozenset[str]], ...]] = (
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?(?:python[0-9.]*\s+-m\s+)?poetry\b"),
     frozenset({"add", "remove", "install", "update", "lock"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?(?:python[0-9.]*\s+-m\s+)?pip[0-9.]*\b"),
     frozenset({"install", "uninstall"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?(?:npm|pnpm|yarn)\b"),
     frozenset({"install", "i", "add", "remove", "uninstall", "un", "update", "up", "ci"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?cargo\b"),
     frozenset({"add", "remove", "update", "install"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?go\b"),
     frozenset({"get", "install"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?gem\b"),
     frozenset({"install", "uninstall", "update"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?composer\b"),
     frozenset({"require", "install", "update", "remove"})),
    (re.compile(r"(?:^|[\s;&|(`])(?:[^\s;&|]*/)?uv\b"),
     frozenset({"add", "remove", "sync", "install", "pip"})),
)

#: A flag that turns an install into a report of what would happen.
_DRY_RUN_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|\s)--dry-run\b")

def _is_package_manager_write(segment: str) -> bool:
    """Whether one shell segment mutates a manifest or a lockfile (F29).

    Args:
        segment: One shell segment, quotes already blanked by the caller.

    Returns:
        ``True`` when a package manager is invoked with a mutating verb and no `--dry-run`.
    """
    if _DRY_RUN_RE.search(segment):
        return False
    for program, verbs in _MANAGER_WRITES:
        match = program.search(segment)
        if match is None:
            continue
        rest = segment[match.end() :].strip()
        tokens = rest.split()
        if not tokens:
            return False
        verb = tokens[0].lower()
        if verb in verbs:
            return True
        # `go mod tidy` is two words; the pair is the verb.
        if verb == "mod" and len(tokens) > 1 and tokens[1].lower() == "tidy":
            return True
    return False


def _is_write_command(command: str) -> bool:
    """Whether a shell command would change the filesystem.

    Reads only the part a shell acts on: text inside quotes is ignored, except where the
    quotes are the shell's way of passing a command ({@link _executed_quoted_spans}) or a
    heredoc body that an interpreter runs ({@link _heredoc_bodies_are_executed}).

    Args:
        command: Raw command line.

    Returns:
        ``True`` when the command writes.
    """
    syntax = _syntax_only(command)
    if _WRITE_COMMAND_RE.search(syntax) or any(
        pattern.search(syntax) for pattern in _VERB_WRITE_COMMAND_RE
    ):
        return True
    # A redirection whose **destination is quoted** used to be invisible: `_syntax_only` blanks the
    # quoted span, so `echo x > "src/main.py"` lost both the target and the operand the pattern needs
    # after `>` — a write classified as a read (TASK-090 CR-12). The operator itself is syntax
    # wherever it stands, so it is looked for in the raw command; a `>` *inside* quotes stays text,
    # which is the check below. `_redirect_destinations` does that split once, in one place.
    if _redirect_destinations(command):
        return True
    # F29: a package manager invoked with a mutating verb writes `pyproject.toml` or a lockfile.
    # Checked per segment, because `cd x && poetry add y` is one command line and only the second
    # segment writes.
    for segment in re.split(r"[;&|\n]+", _syntax_only(command)):
        if _is_package_manager_write(segment):
            return True
    for span in _executed_quoted_spans(command):
        if _WRITE_COMMAND_RE.search(_syntax_only(span)):
            return True
    return _heredoc_bodies_are_executed(command)

#: The destination of a shell redirection, as a path. Discard targets are excluded for the same
#: reason: `/dev/null` is not a file the phase ban is about.
_REDIRECT_TARGET_RE: Final[re.Pattern[str]] = re.compile(
    rf">>?[ \t]*(?!(?:{_DISCARD_TARGET_RE}))([^&|\s;]+)"
)

#: The arguments of a shell command that writes to named paths. The path is what the
#: phase ban is about, and taking it from the command is how a write to the ledger can be
#: told from a write to production code in the same line.
#:
#: Measured gap (2026-11-27): `rsync -a src/ scratch/` and `tar xf a.tgz -C scratch` write files
#: and were classified as reads, because neither name appeared here. That is a bypass of every
#: phase rule, not a cosmetic omission, so the archivers and copy tools come first in the list.
_WRITE_TARGET_COMMANDS_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[;&|]\s*)(?:rsync|tar|unzip|cpio|scp|install|mv|cp|rm|tee|touch|mkdir|rmdir|truncate"
    r"|sed\s+-i[^\s]*|perl\s+-i[^\s]*|dd|chmod|chown|ln\s+-s"
    rf"|git\s+(?:apply|checkout|restore|reset|commit)|git\s+stash{_STASH_READ})\b"
    r"([^\n;&|]*)"
)

#: Harness tool names that write files, lowercased per harness.
_WRITE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "write",
        "edit",
        "multiedit",
        "strreplace",
        "notebookedit",
        "applypatch",
        "writefile",
        "editfile",
        "search_replace",
        "insert_edit_into_file",
    }
)

#: Harness tool names that run shell commands.
_SHELL_TOOLS: Final[frozenset[str]] = frozenset({"bash", "shell", "exec", "run_terminal_cmd", "terminal"})

#: Keys whose presence means "this payload carries content to be written". A payload with a place and
#: one of these is a write **whatever the tool is called** — the harnesses disagree on names and agree
#: on shape, so the shape is what the gate can rely on (invariant 52).
_CONTENT_KEYS: Final[tuple[str, ...]] = (
    "content",
    "new_string",
    "newStr",
    "new_str",
    "newText",
    "new_text",
    "new_source",
    "replacement",
    "patch",
    "diff",
    "edits",
    "insert",
)

#: Keys whose presence means "this payload names a place". Without content it is a read: a path and
#: nothing to put at it.
_PLACE_KEYS: Final[tuple[str, ...]] = (
    "file_path",
    "filePath",
    "path",
    "target_file",
    "notebook_path",
    "file",
    "source_path",
    "destination",
)

#: Keys that carry a nested call. A proxy renames nothing and hides the real tool inside its payload;
#: `CallDynamicTool` is Cursor's, with 1 330 recorded calls and no exception (invariant 52).
_PROXY_NAME_KEYS: Final[tuple[str, ...]] = ("toolName", "tool_name", "name")
_PROXY_ARGS_KEYS: Final[tuple[str, ...]] = ("arguments", "args", "input", "tool_input")

#: Keys a *query* carries: they select something from a place rather than replace it. They make a
#: payload a read even with no place, because "find what matches this" cannot write.
_SELECTOR_KEYS: Final[tuple[str, ...]] = (
    "pattern",
    "query",
    "regex",
    "search",
    "glob_pattern",
    "globPattern",
    "output_mode",
    "head_limit",
    "max_results",
    "questions",
)

#: Verb fragments that make a name a **reader**. Fragments, not names: a harness may call its reader
#: `read_file`, `ReadFile`, `file_read` or `cat`; the verb survives all four, an exact list does not
#: (invariant 52). Matched against **tokens**, not substrings: `frobnicate` contains `cat`, and a
#: substring test called it a reader — measured, and it is the reason this matcher splits on case and
#: separators before comparing.
_READ_VERBS: Final[tuple[str, ...]] = (
    "read",
    "cat",
    "show",
    "get",
    "list",
    "ls",
    "find",
    "search",
    "grep",
    "rg",
    "glob",
    "fetch",
    "view",
    "stat",
    "head",
    "tail",
    "preview",
    "inspect",
    "query",
    "print",
)

#: Verb fragments that make a name a **writer**. These win over the read verbs when both appear, so
#: `read_and_write` is a write: the dangerous reading of an ambiguous name is the one to take.
_WRITE_VERBS: Final[tuple[str, ...]] = (
    "write",
    "edit",
    "create",
    "delete",
    "remove",
    "rm",
    "unlink",
    "move",
    "rename",
    "copy",
    "mkdir",
    "touch",
    "truncate",
    "patch",
    "replace",
    "insert",
    "append",
    "save",
    "put",
    "upload",
    "format",
    "chmod",
    "chown",
    "install",
    "commit",
    "push",
    "apply",
)

#: Tools that provably cannot mutate the filesystem. Anything outside all three sets is
#: *unknown*, and unknown is not silently allowed: during an active run it fails closed, because
#: a harness renaming a tool must not turn the gate into decoration. Adding a name here is a
#: deliberate act, and each name in this list came from a captured payload or a documented event —
#: the list is a classification of what the harness can send, not a guess about this project.
_SAFE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "read",
        "readfile",
        "readlints",
        "grep",
        "search",
        "glob",
        "list",
        "ls",
        "find",
        "webfetch",
        "websearch",
        "fetch",
        "task",
        "subagent",
        "todowrite",
        "todoread",
        "notebookread",
        "getdynamictools",
        "awaitshell",
        "switchmode",
        "updatecurrentstep",
        "think",
        "ask",
        "askquestion",
        # OpenCode's native skill loader: the payload is `{"id": …}`, which names neither a place
        # nor a command, so the name is the only evidence — and loading a skill reads a `SKILL.md`
        # into the conversation. It cannot write a project file (TASK-079.6).
        "skill",
    }
)

#: Prefix a harness uses for an MCP tool. Measured: Cursor sends ``MCP:tavily_search`` — not
#: ``CallDynamicTool`` and not ``mcp__server__tool``, both of which were guesses (B-3/B-4).
#: An MCP tool is a read as far as the filesystem is concerned: it cannot write a project file,
#: so it is allowed during a run. Refusing it denied phase 3 its only search channel.
_MCP_PREFIXES: Final[tuple[str, ...]] = ("mcp:", "mcp__")

#: Verbs that mean an MCP call mutates remote state (vector DB, indexes, collections).
#: Project-FS classification still treats ``mcp:`` as a non-write; when no ledger can be
#: selected we refuse these so an ambiguous run cannot rebuild or wipe remote stores
#: (TASK-102.3).
_MCP_REMOTE_MUTATION_VERBS: Final[frozenset[str]] = frozenset(
    {
        "index",
        "reindex",
        "clear",
        "add",
        "create",
        "delete",
        "remove",
        "put",
        "upload",
        "drop",
        "write",
        "edit",
        "insert",
        "append",
        "truncate",
    }
)


def _declared_mcp_servers(event: dict[str, Any]) -> tuple[str, ...]:
    """MCP server names the harness declared for this call.

    OpenCode names an MCP tool ``<server>_<tool>`` with no ``mcp__`` prefix (measured 2.4.3:
    ``agent-search_health``), so a prefix rule cannot recognise it without knowing the servers.
    The V2 plugin reads them from OpenCode and states them in the payload; the gate treats that
    statement as configuration, not as a guess.

    Args:
        event: Hook payload.

    Returns:
        Lowercased server names, or ``()`` when the harness declared none.
    """
    raw = event.get("mcp_servers")
    if not isinstance(raw, list):
        return ()
    return tuple(
        value.strip().lower()
        for value in raw
        if isinstance(value, str) and value.strip()
    )


def _is_mcp_tool(tool: str, servers: Sequence[str]) -> bool:
    """Whether ``tool`` is an MCP tool of one of the declared servers.

    The separator is required: ``agent-searchx_health`` is not a tool of ``agent-search``, and a
    bare ``startswith(server)`` would make a typo in a server name an allow.

    Args:
        tool: Lowercased tool name.
        servers: Declared MCP server names.

    Returns:
        True when the name is ``<declared server>_<tool>``.
    """
    return any(tool.startswith(f"{server}_") for server in servers)


def _mcp_bare_name(tool: str) -> str:
    """Strip an MCP harness prefix, leaving the tool's own name.

    Args:
        tool: Lowercased tool name as the harness sent it.

    Returns:
        Name without ``mcp:`` / ``mcp__``.
    """
    if tool.startswith("mcp:"):
        return tool[4:]
    if tool.startswith("mcp__"):
        return tool[5:]
    return tool


def _is_remote_mutating_mcp(
    tool: str, args: dict[str, Any], mcp_servers: Sequence[str]
) -> bool:
    """Whether this call is MCP that mutates remote (non-project) state.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments (may carry a proxy / namespace).
        mcp_servers: Declared MCP server names.

    Returns:
        ``True`` when the call should be refused without a determinate ledger.
    """
    effective = tool
    inner = _unwrap_proxy(tool, args)
    if inner is not None:
        effective = inner[0]
    looks_mcp = (
        effective.startswith(_MCP_PREFIXES)
        or tool.startswith(_MCP_PREFIXES)
        or _is_mcp_tool(effective, mcp_servers)
        or _is_mcp_tool(tool, mcp_servers)
    )
    if not looks_mcp:
        namespace = ""
        for key in ("namespace", "mcp_server", "server"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                namespace = value.strip().lower()
                break
        # Cursor's own namespace is not remote MCP; anything else on a proxy is.
        if not namespace or namespace == "cursor":
            return False
        looks_mcp = True
    if not looks_mcp:
        return False
    bare = _mcp_bare_name(effective)
    tokens = _name_tokens(bare)
    return any(token in _MCP_REMOTE_MUTATION_VERBS for token in tokens) or _name_says_write(bare)


def _allowed_without_ledger(
    tool: str, args: dict[str, Any], *, mcp_servers: Sequence[str] = ()
) -> bool:
    """Whether a call may proceed when no single ledger can be selected.

    Ambiguous or unreadable ledgers fail closed for writes and remote-mutating MCP
    (TASK-102.3); ordinary reads and read-only RAG stay open.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.
        mcp_servers: Declared MCP server names.

    Returns:
        ``True`` when the call is read-only retrieval and safe without a run ledger.
    """
    try:
        is_write, detail = _is_write_attempt(tool, args, mcp_servers=mcp_servers)
    except (UnknownToolError, UnreadableCommandError):
        return False
    if is_write:
        return False
    if tool in _SHELL_TOOLS:
        if _escalation_in(detail or ""):
            return False
        if _is_inline_script(detail):
            return False
    if _is_remote_mutating_mcp(tool, args, mcp_servers):
        return False
    return True
#: Ledger lines that select the phase-gate mode. Anchored: a ledger describing a
#: marker must not satisfy either selector.
_PHASE_GATE_ON_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}Phase gate:[ \t]*on\b", re.MULTILINE | re.IGNORECASE
)
_PHASE_GATE_OFF_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}Phase gate:[ \t]*off\b", re.MULTILINE | re.IGNORECASE
)


@dataclass(frozen=True)
class Verdict:
    """Decision for one tool call.

    Attributes:
        allow: Whether the call may proceed.
        reason: Message for the agent when denied; empty when allowed.
        verdict_of: Stable identifier of the rule that refused (§5.4). Recorded in the
            journal so a refusal can be classified without parsing its wording — a reworded
            `why` used to break that classification silently (TASK-086 F10).
        diagnostic: Runtime diagnostic when the gate could not record its decision.
    """

    allow: bool
    reason: str = ""
    verdict_of: str = ""
    diagnostic: str = ""


@dataclass(frozen=True)
class RecordLink:
    """One entry of a hypothesis's ``#### Records`` list.

    Attributes:
        id: Record that produced the verdict, e.g. ``"F3"``.
        verdict: Verdict keyword as written, e.g. ``"REFUTED"``.
        reason: Text after the verdict, as written. Only ``SKIPPED`` requires it — an
            unexplained skip is indistinguishable from a forgotten one (§5.1).
    """

    id: str
    verdict: str
    reason: str = ""


@dataclass(frozen=True)
class Hypothesis:
    """A ``### H<n>`` sub-task (§5.1).

    Attributes:
        id: Hypothesis id, e.g. ``"H2"``.
        assertion: The one-line claim from the heading.
        rank: Probe order, 1-based; ``0`` when absent or unreadable.
        status: Derived from ``records``, never read from the ``Status`` field.
        declared_status: The ``Status`` table field as written; only compared, never trusted.
        proposed: Record that introduced the hypothesis.
        origin: ``description`` (phase 2) or ``logs+search`` (phase 3).
        mechanism: How the cause produces the symptom.
        prediction: What will be observed if the cause is right.
        discriminator: How it differs from a neighbouring hypothesis.
        records: Verdict history, oldest first.
    """

    id: str
    assertion: str
    rank: int
    status: str
    declared_status: str
    proposed: str
    origin: str
    mechanism: str
    prediction: str
    discriminator: str
    records: list[RecordLink]


@dataclass(frozen=True)
class Record:
    """A ``### F<n>`` record: one baseline, research round, or probe (§5.2).

    Attributes:
        id: Record id, e.g. ``"F5"``.
        title: Heading text after the en dash.
        kind: ``route``, ``research``, or ``probe`` — distinguishes the writer.
        scope: ``task`` or a hypothesis id.
        responds_to: Previous record in the chain, or empty.
        supersedes: Record this one replaces, or empty.
        outcome: ``Outcome`` table field, verbatim.
        body: Full block text, for markers that live in prose.
        source: File the block was read from, for a refusal that names where it looked. Empty for
            an inline ledger, where there is no file to name.
    """

    id: str
    title: str
    kind: str
    scope: str
    responds_to: str
    supersedes: str
    outcome: str
    body: str
    source: str = ""


class UnknownToolError(RuntimeError):
    """The payload names a tool the gate cannot classify as write or read-only.

    Raised instead of assuming "not a write". A harness that renames a tool, or a
    payload shape the gate has not seen, is a broken wiring: failing closed makes
    it visible on the first call, where silence would let it run for weeks.
    """


class UnreadableCommandError(RuntimeError):
    """A shell tool arrived without a readable command string."""


class UnreadablePayloadError(RuntimeError):
    """stdin held something that is not a JSON object."""


class CounterResetError(RuntimeError):
    """A counter reset that the operator did not authorize.

    ``A`` is the only counter that can be reset, and only by the operator. An
    agent-written reset would make the limit decorative.
    """


class AmbiguousMarkerError(RuntimeError):
    """A marker whose value cannot be determined without guessing."""


class LedgerNotFoundError(RuntimeError):
    """A project contract declares a run, but the ledger it points at cannot be found.

    Raised rather than returning ``None``: "no run is under way" and "I was told there is a run
    and cannot find it" are different answers, and only the first may allow a write. Answering
    ``None`` to both is how the gate turned itself off without a word (spec §0).
    """


class ContractMissingError(RuntimeError):
    """No project contract anywhere above the project directory.

    The plugin cannot do its job without one: the agent would not know the test command, where
    findings go, or what the project forbids (spec §6 phase 0). Raised so the harness reports a
    refusal with a recommendation, rather than leaving a silent gate that protects nothing.
    """


def _allow(note: str = "") -> Verdict:
    """Return an allow verdict, optionally with a note for stderr.

    Args:
        note: Diagnostic text; never shown to the agent as a denial.

    Returns:
        An allowing :class:`Verdict`.
    """
    if note:
        print(f"bugfixer-gate: {note}", file=sys.stderr)
    return Verdict(allow=True)


#: TASK-091 ST-7: every ``verdict_of`` quotes one invariant sentence from the spec.
#: The sentence must appear verbatim in ``docs/bug-fixer-v3-spec.md`` (tested).
RULE_QUOTES: Final[dict[str, tuple[int, str, str]]] = {
    "outside-project": (
        43,
        "Write only inside the open project.",
        "Keep temporary files inside the project (`logs/` or the contract's Raw dumps).",
    ),
    "inline-script": (
        51,
        "An inline script is refused unconditionally, and the exit is named.",
        "Write `probes/<name>.py` (new file), then `python3 probes/<name>.py`.",
    ),
    "phase-ban": (
        53,
        "In phase 4 the gate traces two things: secrets and the project boundary.",
        "Advance to phase 4 with a named hypothesis, or set `Phase gate: off` for tooling.",
    ),
    "attempt-cap": (
        3,
        "`A` = 10 → `LIMIT_REACHED` (journal advances to phase 5 atomically with the status); the 11th `Attempt` is rejected",
        "Write `STATUS: LIMIT_REACHED` — that enters phase 5 where the report is written.",
    ),
    "terminal-status": (
        54,
        "A finished status is written by a phase that ran.",
        "Do not edit production code on a finished run; reopen via the documented path if needed.",
    ),
    "terminal-phase": (
        54,
        "A finished status is written by a phase that ran.",
        "Advance to phase 5 first (`bugfixer state <ledger> advance 5 --edge PROVEN --evidence …`).",
    ),
    "terminal-field": (
        19,
        "`STATUS:` and `## Report` are written together; a status without a report → `deny`",
        "Add the missing `## Report` (or `## Remaining` / blocked fields) in the same ledger write.",
    ),
    "secret-in-record": (
        26,
        "What is forbidden is writing a secret, not access to the files it lives in",
        "Remove the secret from the ledger/records, then retry the status write.",
    ),
    "journal-write": (
        33,
        "The runtime writes the journal, not the agent.",
        "Use `bugfixer state <ledger> advance <phase> --evidence <why>`.",
    ),
    "privilege-escalation": (
        55,
        "Privilege escalation is refused by the gate, in every phase, whatever the call does with it.",
        "Print the privileged command for the operator; do not run sudo/su/doas/pkexec/runuser.",
    ),
    "changelog-evidence": (
        49,
        "`CHANGELOG.md` — only after proof.",
        "Record `ФАКТ (GREEN):` and `tested: <n>%` (or docs_changed/tests_changed) before the entry.",
    ),
    "table-form": (
        17,
        "Every marker from §4 has a writer step.",
        "Write `Attempt N consumed` on its own line, not inside a table cell.",
    ),
    "fail-closed": (
        0,
        "Something not understood is not a \"no\".",
        "Fix the unreadable state (payload, ledger, journal) and retry.",
    ),
    "no-ledger": (
        37,
        "No contract — no gate.",
        "Run `bugfixer init` / create the task file matching the contract pattern.",
    ),
    "legacy-ledger": (
        17,
        "Every marker from §4 has a writer step.",
        "Migrate the ledger to the 3.0 shape (`### H<n>`, `### F<n>`) or start a new task.",
    ),
    "unreadable-status": (
        15,
        "An unreadable `STATUS:` → `deny`, not \"probably `RUNNING`\"",
        "Set `STATUS:` to one of RUNNING, DONE, PARTIAL, LIMIT_REACHED, BLOCKED.",
    ),
    "unreadable-payload": (
        0,
        "Something not understood is not a \"no\".",
        "Send a parseable hook payload with tool name and arguments.",
    ),
    "unreadable-command": (
        0,
        "Something not understood is not a \"no\".",
        "Pass a readable shell command string; do not leave the command empty.",
    ),
    "unknown-tool": (
        52,
        "The payload decides, the tool's name only helps.",
        "Use a tool whose payload names a path, command, or selector the gate can classify.",
    ),
    "counter-reset": (
        54,
        "A finished status is written by a phase that ran.",
        "Fix the counter-reset line shape, or write `STATUS: LIMIT_REACHED` at the cap.",
    ),
    "whole-file-read": (
        56,
        "A large file is read by range, not whole.",
        "Pass `offset`/`limit`, or run `bugfixer read <ledger> <plan>` / `bugfixer read --symbol <name>`.",
    ),
    "mirrored-user-file": (
        57,
        "After mirror, the run's ledger is under `.dg_bug_fixer`.",
        "Use `bugfixer mirror <user-file> --brief-report --subtask ST-k --verdict \"…\" "
        "--full-report <mirror-ST-file>`; write findings only under the mirror.",
    ),
}

#: TASK-091 ST-4: refuse a Read with no offset when the file has more than this many lines.
WHOLE_FILE_LINE_CAP: Final[int] = 400


def _whole_file_read_problem(
    tool: str, args: dict[str, Any], ledger: Path
) -> str | None:
    """Refuse a whole-file Read of a large file (TASK-091 ST-4).

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.
        ledger: Active ledger (for project root).

    Returns:
        Refusal text, or ``None`` when the call is allowed.
    """
    if tool in _SHELL_TOOLS:
        return None
    name = tool.lower().replace("-", "_")
    # Cursor's Read, and common aliases — not every tool whose name merely contains "read".
    if name not in {"read", "read_file", "readfile"}:
        return None
    if args.get("offset") is not None or args.get("limit") is not None:
        return None
    raw = args.get("path") or args.get("file_path") or args.get("target_file")
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw.strip().strip("\"'`")).expanduser()
    if not candidate.is_absolute():
        candidate = _project_of(ledger) / candidate
    if not candidate.is_file():
        return None
    try:
        line_count = sum(1 for _ in candidate.open(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if line_count <= WHOLE_FILE_LINE_CAP:
        return None
    return (
        f"whole-file Read of {candidate.name} ({line_count} lines) without offset/limit. "
        f"Files over {WHOLE_FILE_LINE_CAP} lines must be read by range "
        f"(`offset`/`limit`) or via `bugfixer read <ledger> <plan>` / "
        f"`bugfixer read --symbol <name>` (TASK-091 ST-4)."
    )


def _quoted_refusal(reason: str, *, verdict_of: str) -> str:
    """Append Rule / Fix lines when a quote is registered for ``verdict_of`` (ST-7).

    Args:
        reason: What the call did / why it is refused.
        verdict_of: Stable rule id.

    Returns:
        Refusal text including the quote when one exists.
    """
    quote = RULE_QUOTES.get(verdict_of)
    if quote is None:
        return reason
    if "Rule (invariant" in reason and "\nFix:" in reason:
        return reason
    number, sentence, fix = quote
    return (
        f"{reason.rstrip()}\n"
        f"Rule (invariant {number}): \"{sentence}\"\n"
        f"Fix: {fix}"
    )


def _deny(reason: str, *, verdict_of: str) -> Verdict:
    """Return a deny verdict with an actionable reason.

    Args:
        reason: What the agent must do instead.
        verdict_of: Stable identifier of the rule refusing (§5.4). Required rather than
            defaulted: an unclassified refusal is the defect this field exists to remove,
            and a default would let a new `_deny` site reintroduce it silently.

    Returns:
        A denying :class:`Verdict`.
    """
    return Verdict(
        allow=False,
        reason=_quoted_refusal(reason, verdict_of=verdict_of),
        verdict_of=verdict_of,
    )


def _fail_closed(message: str) -> NoReturn:
    """Deny on an internal error that cannot be safely interpreted.

    Args:
        message: What went wrong and how to fix it.
    """
    verdict = _deny(f"{message} (gate failed closed; fix the state or stop the run)", verdict_of="fail-closed")
    _emit(verdict)
    raise SystemExit(EXIT_DENY)


def _emit(verdict: Verdict) -> None:
    """Print the verdict as JSON and exit with the matching code.

    Args:
        verdict: Decision to report.
    """
    payload = {
        "permission": "allow" if verdict.allow else "deny",
        # Machine-readable rule id: a host can tell a setup failure from a real refusal
        # without parsing English prose. Harnesses that only read `permission` ignore it.
        "verdict": verdict.verdict_of,
    }
    if verdict.reason:
        payload["agent_message"] = verdict.reason
        payload["user_message"] = verdict.reason
    if verdict.diagnostic:
        payload["diagnostic"] = verdict.diagnostic
    print(json.dumps(payload))


# --- payload -----------------------------------------------------------------


def _tool_name(event: dict[str, Any]) -> str:
    """Extract the tool name from a harness payload.

    Args:
        event: Harness event as parsed from stdin.

    Returns:
        Lowercased tool name, or an empty string when absent.
    """
    for key in ("tool_name", "toolName", "tool"):
        value = event.get(key)
        if isinstance(value, str) and value:
            return value.lower()
    return ""


def _tool_input(event: dict[str, Any]) -> dict[str, Any]:
    """Extract the tool arguments from a harness payload.

    Args:
        event: Harness event.

    Returns:
        Tool arguments, or an empty dict when the payload carries none.

    Raises:
        UnreadablePayloadError: When the arguments are a string that is not JSON —
            silently returning ``{}`` would make the call unclassifiable and, before
            this change, allowed.
    """
    for key in ("tool_input", "toolInput", "args", "arguments", "input"):
        value = event.get(key)
        if isinstance(value, dict):
            return value
        if isinstance(value, str) and value.strip():
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise UnreadablePayloadError(
                    f"tool arguments in {key!r} are not valid JSON: {exc}"
                ) from exc
            if isinstance(parsed, dict):
                return parsed
            raise UnreadablePayloadError(
                f"tool arguments in {key!r} parsed to a {type(parsed).__name__}, not an object"
            )
    return {}


def _target_path(args: dict[str, Any]) -> str:
    """Extract the file path a write tool is aimed at.

    Args:
        args: Tool arguments.

    Returns:
        Path as written by the agent, or an empty string.
    """
    for key in ("file_path", "filePath", "path", "target_file", "notebook_path", "destination", "file"):
        value = args.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _shell_command(args: dict[str, Any]) -> str:
    """Extract the command line a shell tool would run.

    Args:
        args: Tool arguments.

    Returns:
        Command string, or an empty string when the payload names none.
    """
    for key in ("command", "cmd", "script", "command_line", "commandLine"):
        value = args.get(key)
        if isinstance(value, str):
            return value
    return ""


def _name_tokens(tool: str) -> list[str]:
    """Split a tool name into its words.

    Harnesses spell the same action `read_file`, `ReadFile`, `file-read` and `readFile`, so the name is
    split on case changes, underscores, dashes and dots. Matching verbs against these tokens is what
    keeps `frobnicate` from reading as `cat` — a substring test did exactly that, measured.

    Args:
        tool: Tool name as the harness sent it.

    Returns:
        Lowercase words, in order.
    """
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", tool)
    return [word for word in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if word]


def _name_says_write(tool: str) -> bool:
    """Whether the tool's own name announces a write.

    The second signal, used where the payload cannot decide: `delete` names a path and nothing else,
    and is indistinguishable from a read by shape alone. Its name is the only thing that says which.

    The lists are **verbs**, matched against the name's words: a harness may call its reader
    `read_file`, `ReadFile` or `file_read`, and a list of exact spellings would have to grow with every
    release of every harness. A write verb wins over a read verb, so an ambiguous `read_and_write` is
    read as a write — the dangerous reading is the one to take.

    Args:
        tool: Tool name.

    Returns:
        ``True`` when one of the name's words is a write verb.
    """
    tokens = _name_tokens(tool)
    return any(token in _WRITE_VERBS for token in tokens) or tool.lower() in _WRITE_TOOLS


def _name_says_read(tool: str) -> bool:
    """Whether the tool's own name announces a read.

    Args:
        tool: Tool name.

    Returns:
        ``True`` when one of the name's words is a read verb and no word is a write verb.
    """
    if _name_says_write(tool):
        return False
    tokens = _name_tokens(tool)
    return any(token in _READ_VERBS for token in tokens) or tool.lower() in _SAFE_TOOLS


def _unwrap_proxy(tool: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The call a proxy payload carries, if it carries one.

    A proxy is a wrapper the harness inserts: the real tool is named inside the payload and its own
    arguments sit one level down. Cursor's `CallDynamicTool` is the measured case — 1 330 calls in this
    repository's transcripts, every one refused by name while the inner tool was `TodoWrite`,
    `SwitchMode`, `Read` or `Write`.

    Unwrapping is **not** a bypass: the inner call is classified by the same rules, so a wrapper around
    `Write` is still a write and a wrapper around an unknown tool still fails closed.

    Args:
        tool: Lowercased outer tool name.
        args: Outer payload.

    Returns:
        ``(inner_tool, inner_args)`` when the payload is a nested call, else ``None``.
    """
    if tool in _SHELL_TOOLS or tool in _WRITE_TOOLS or tool in _SAFE_TOOLS:
        # A known tool is classified by its own name; nothing inside it is a second call.
        return None
    inner_name = ""
    for key in _PROXY_NAME_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            inner_name = value.strip().lower()
            break
    if not inner_name:
        return None
    # Invariant 52: a nested call **names an inner tool and carries its arguments**. A payload with a
    # `name` field and no arguments container is not a proxy — it is a tool that happens to have a
    # field called `name`, and reclassifying it by that field let a write hide behind `name: "read"`
    # (TASK-090 CR-16). The shape decides when the payload describes its own action.
    if not any(key in args for key in _PROXY_ARGS_KEYS):
        return None
    inner_args: dict[str, Any] = {}
    for key in _PROXY_ARGS_KEYS:
        value = args.get(key)
        if isinstance(value, dict):
            inner_args = value
            break
    return inner_name, inner_args


def _payload_shape(args: dict[str, Any]) -> str:
    """What a payload can be told to do, by its keys alone.

    Args:
        args: Tool arguments.

    Returns:
        ``command``, ``write``, ``read`` or ``unknown``.
    """
    if _shell_command(args):
        return "command"
    has_place = any(key in args for key in _PLACE_KEYS)
    has_content = any(key in args for key in _CONTENT_KEYS)
    if has_place and has_content:
        return "write"
    if has_place:
        # A place with no content is a read **only when nothing says otherwise**: `{path}` is also the
        # shape of `delete`. The verdict for this shape is decided with the name; see
        # :func:`_is_write_attempt`.
        return "place"
    if any(key in args for key in _SELECTOR_KEYS):
        # A selector cannot write: "find what matches this" has nothing to put at a place.
        return "read"
    return "unknown"


#: Programs that take the machine's privileges. Refused by **form**, in every phase, before the
#: read/write classification: `sudo cat file` is a read by intent and an escalation by effect, and a
#: rule that fires only on writes would let an agent take root to read a file (invariant 55).
_ESCALATION_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[;&|]\s*|\b(?:env|command|nohup|time|nice|exec|xargs)\s+)"
    r"(sudo|su|doas|pkexec|runuser)(?=\s|$)",
    re.IGNORECASE,
)


def _escalation_in(command: str) -> str | None:
    """The privilege-escalation program this command runs, if any.

    The command line is scanned with its quoted spans blanked, so a mention is not an act:
    `echo "sudo make install"` writes no file and takes no privilege, and refusing it would be the
    quoted-span false positive already measured at 96 of 3312 commands (invariant 45a).

    Args:
        command: Raw shell command line.

    Returns:
        The program name as written, or ``None``.
    """
    match = _ESCALATION_RE.search(_syntax_only(command))
    return match.group(1) if match else None


def _privilege_refusal(program: str) -> str:
    """The refusal for a call that would run as another user (invariant 55).

    Args:
        program: The escalation program as written.

    Returns:
        The refusal message, naming what to do instead — an escalation the agent cannot perform is
        still work that has to happen, and the operator is the one who performs it.
    """
    return (
        f"this runs `{program}`, which changes who the command runs as. The plugin never escalates "
        "privilege: an agent that can become root has no boundary left to test against, and the "
        "harness cannot show the operator what was done under it. Run the privileged step "
        "yourself, outside the session, and paste the result back — spec §15, invariant 55."
    )


def _is_write_attempt(
    tool: str, args: dict[str, Any], *, mcp_servers: Sequence[str] = ()
) -> tuple[bool, str]:
    """Classify a tool call as a write or not.

    Four answers, because "not a write" and "I cannot tell" are different:

    * a shell call whose command writes, or a payload with a place **and** content -> ``(True, detail)``;
    * a known read-only tool, or a payload with a place and no content -> ``(False, "")``;
    * a proxy — unwrapped, and its inner call classified by these same rules;
    * anything else -> the gate raises, because guessing here is how a broken wiring becomes an allow.

    **The payload decides, the name only helps** (invariant 52). A name list cannot cover every
    harness — Cursor renames tools, Claude Code and Codex spell them differently — so an unknown name
    with a readable payload is judged on what it does. The name lists remain for payloads that say
    nothing (`todo`, `thinking`): there the shape cannot help and the name is all there is.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.

    Returns:
        ``(True, path_or_command)`` when the call mutates the filesystem.

    Raises:
        UnknownToolError: When the call cannot be classified either way.
        UnreadableCommandError: When the tool is a shell but no command is present.
    """
    if tool in _SHELL_TOOLS:
        command = _shell_command(args)
        if not command:
            raise UnreadableCommandError(
                f"shell tool {tool!r} carried no readable command in its payload "
                f"(keys seen: {sorted(args)})"
            )
        return _is_write_command(command), command
    # Invariant 52, in its own order: **(1)** a nested call, **(4)** a place decided by the name,
    # **(3)** a place with content, then the safe/MCP names. The shape test for `command`/`write` used
    # to come after the name tests, so a write could hide behind a name the gate trusts — measured
    # 2026-11-30 (TASK-090 CR-11/17): `mcp__filesystem__write_file` and a tool called `list` both wrote
    # production code in phase 1 and were allowed. A name is a hint about a payload that says nothing;
    # it is never evidence against a payload that says "write this here".
    inner = _unwrap_proxy(tool, args)
    if inner is not None:
        return _is_write_attempt(inner[0], inner[1], mcp_servers=mcp_servers)
    shape = _payload_shape(args)
    if shape == "command":
        command = _shell_command(args)
        return _is_write_command(command), command
    if shape == "write":
        return True, _target_path(args)
    if tool in _WRITE_TOOLS:
        return True, _target_path(args)
    if tool in _SAFE_TOOLS or tool.startswith(_MCP_PREFIXES) or _is_mcp_tool(tool, mcp_servers):
        return False, ""
    if shape == "read":
        return False, ""
    if shape == "place":
        # A place and nothing to put at it: a read if the name says so, a write if the name says so.
        # `delete` and `rm_file` are this shape and are writes; `read_file` and `cat` are reads. A name
        # that says neither leaves the call unreadable, and that is a refusal — not a guess.
        if _name_says_write(tool):
            return True, _target_path(args)
        if _name_says_read(tool):
            return False, ""
        # A selector beside a place is a query: `{path, pattern}` cannot write anything, whatever the
        # tool is called.
        if any(key in args for key in _SELECTOR_KEYS):
            return False, ""
        raise UnknownToolError(
            f"tool {tool!r} names a path but nothing to put at it, and its name says neither read nor "
            "write, so the gate cannot tell a read from a delete "
            f"(keys seen: {sorted(args)}). Rename the tool or use a known one."
        )
    # No place/command: the name is the only signal. `list_collections` via CallDynamicTool is this
    # shape; refusing it as unknown blocked RAG while a ledger was ambiguous (TASK-102.3).
    if _name_says_write(tool):
        return True, _target_path(args) or tool
    if _name_says_read(tool):
        return False, ""
    raise UnknownToolError(
        f"tool {tool!r} is neither a known write tool, a known shell tool, nor a known "
        "read-only tool, and its payload names neither a place nor a command "
        f"(keys seen: {sorted(args)})"
    )


# --- ledger ------------------------------------------------------------------


def _resolve_ledger(
    event: dict[str, Any], explicit: str | None, *, dev_plugin: bool = False
) -> Path | None:
    """Find the ledger this run writes to.

    Three sources, in order, and the order is deliberate:

    1. ``--ledger`` from the adapter — an explicit answer beats discovery.
    2. A path in the hook payload (some harnesses pass one).
    3. **The project contract or the working directory.** This is what makes a
       portable install possible: a hook command cannot embed an absolute ledger
       path, because the ledger does not exist when the skill is installed and its
       location differs per project.

    Step 3 reads ``Task/bug file:`` from the contract and takes the newest file
    matching its pattern. Anything else — several candidates that are equally new,
    a pattern that matches nothing — returns ``None``, because guessing which bug is
    being fixed is worse than the gate staying inert.

    Args:
        event: Harness event, which may carry a path and a working directory.
        explicit: ``--ledger`` value from the adapter.
        dev_plugin: Forwarded to discovery so the operator's flag also lifts the
            terminal-ledger fail-closed (TASK-101).

    Returns:
        Path to an existing ledger, or ``None`` when no run can be identified.
    """
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    for key in ("ledger", "ledger_path", "task_file"):
        value = event.get(key)
        if isinstance(value, str) and value:
            candidates.append(value)

    for raw in candidates:
        path = Path(raw).expanduser()
        if path.is_file():
            return path

    root = _project_root(event)
    contract = _find_contract(root)
    project_root = contract.parent.resolve() if contract is not None else root
    return discover_ledger(project_root, dev_plugin=dev_plugin)


def _project_root(event: dict[str, Any]) -> Path:
    """Working directory the hook is called in, or the process directory.

    Cursor documents ``cwd`` for some events and ``workspace_roots`` for all of
    them, and reports ``cwd`` as an empty string for Shell calls in some versions.
    The empty string is treated as absent rather than as the filesystem root.

    Args:
        event: Harness event.

    Returns:
        Directory to search for the contract and the ledger.
    """
    cwd = event.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd).expanduser().resolve()
    roots = event.get("workspace_roots")
    if isinstance(roots, list):
        for root in roots:
            if isinstance(root, str) and root.strip():
                return Path(root).expanduser().resolve()
    return Path.cwd()


#: How many directory levels up to look for the contract.
_CONTRACT_SEARCH_DEPTH: Final[int] = 4

#: The file name, in one place so every message can name it without repeating the literal.
CONTRACT_NAME_HINT: Final[str] = "bug-fixer.project.md"


#: How many opening lines of a ledger can hold a retirement banner. A banner sits at the top,
#: sometimes under a `## Status` heading; a withdrawn sub-task row sits in a table deeper in the file.
#: Twenty-five lines separate the two in this repository, measured by `probes/st25_closed_header.py`:
#: the shallowest sub-task row that must stay live is line 24 of `TASK-071`, and it begins with `|`.
_RETIRED_HEADER_LINES: Final[int] = 25

#: Wording that declares the **ledger itself** retired. The position carries the meaning: the line has
#: to begin with one of these, so prose such as `Prior KEEP (superseded for RAM)` — a retired decision
#: inside a live task — cannot match. The glyph varies (`⛔`, `⏸`, none), so it is stripped, never
#: required. Measured over 131 ledgers: 4 match, and a whole-file marker rule would also drop 3 live
#: ones that use `⛔` for a single withdrawn row.
_RETIRED_PHRASES: Final[tuple[str, ...]] = (
    "superseded",
    "closed as not-actual",
    "no fix will be made",
    "withdrawn",
    "frozen",
)


def ledger_is_retired(text: str) -> bool:
    """Whether the ledger's own header declares it retired.

    A retired ledger is not a run: marking it retired must not be what makes it the newest file,
    which is exactly what happened when TASK-080 was superseded and then won discovery by eight
    seconds over the task the work belonged to (F33, ST-25).

    Args:
        text: Ledger contents.

    Returns:
        ``True`` when one of the opening lines begins with a retirement phrase.
    """
    for line in text.splitlines()[:_RETIRED_HEADER_LINES]:
        # Blockquote / list markers (`> ⛔ FROZEN …`) are the shape TASK-090 used; strip them
        # the same way Phase-gate-off does, so a frozen ledger does not win discovery (CR-33c).
        cleaned = line.strip().lstrip("⛔⏸⏹✅❌⚠>*_- ").lstrip("*").strip().lower()
        if any(cleaned.startswith(phrase) for phrase in _RETIRED_PHRASES):
            return True
    return False


def _mirror_module():
    """Import ``bugfixer.mirror`` with the plugin ``lib/`` on ``sys.path`` when needed."""
    try:
        from bugfixer import mirror as mirror_module
    except ImportError:
        lib = Path(__file__).resolve().parents[1] / "lib"
        if str(lib) not in sys.path:
            sys.path.insert(0, str(lib))
        from bugfixer import mirror as mirror_module
    return mirror_module


def _allowlist_module():
    """Import ``bugfixer.out_of_project`` with ``lib/`` on ``sys.path`` when needed."""
    try:
        from bugfixer import out_of_project as allowlist
    except ImportError:
        lib = Path(__file__).resolve().parents[1] / "lib"
        if str(lib) not in sys.path:
            sys.path.insert(0, str(lib))
        from bugfixer import out_of_project as allowlist
    return allowlist


def _approved_paths(ledger: Path, text: str, root: Path) -> tuple[list[Path], str | None]:
    """The proved allowlist for this ledger, or an operator-facing problem (TASK-120).

    A near miss in the block, a missing proof or a proof for another task is not a reason to
    wait for phase 4: the only person who can repair the block is the operator, in a terminal.
    """
    module = _allowlist_module()
    if not module.has_block(text) and not any(
        line.startswith(module.PREFIX) for line in text.splitlines()
    ):
        return [], None
    try:
        line = module.line_of(text, project=root)
        paths = module.selector(text, project=root)
    except module.MalformedAllowlistError as error:
        return [], (
            f"The allowlist in {ledger} is not the single canonical line the operator could have "
            f"approved: {error}. Ask the operator to run `bugfixer allow-outside <task> add "
            "<paths>` in their terminal; the agent cannot edit this block or the journal."
        )
    proof = journal.last_of(journal.read_events(ledger), "out-of-project-grant")
    if (
        proof is None
        or proof.get("task_id") != _mirror_module().task_id_of(ledger)
        or proof.get("sha256") != module.hash_line(line)
    ):
        return [], (
            f"The allowlist in {ledger} has no matching operator grant proof for this task. Ask "
            "the operator to run `bugfixer allow-outside <task> add <paths>` in their terminal; "
            "the agent cannot grant itself access."
        )
    return paths, None


def _mirror_ledger_if_present(user_ledger: Path, *, project_root: Path) -> Path | None:
    """Return ``.dg_bug_fixer/tasks/<id>/main.md`` when that mirror exists (TASK-092 ST-3).

    Args:
        user_ledger: Candidate from the contract glob (usually ``tasks/TASK-*.md``).
        project_root: Project root used for mirror layout.

    Returns:
        Mirror ``main.md``, or ``None`` when no mirror has been built yet.
    """
    mirror_module = _mirror_module()
    task_id = mirror_module.task_id_of(user_ledger)
    main = mirror_module.mirror_root(project_root, task_id) / "main.md"
    if main.is_file():
        return main.resolve()
    # Also try discovery from the user file's own project root (subdir contracts).
    alt = mirror_module.mirror_root(mirror_module._project_of(user_ledger), task_id) / "main.md"
    if alt.is_file():
        return alt.resolve()
    return None


def _mirrored_user_file_write_problem(
    tool: str, args: dict[str, Any], ledger: Path
) -> str | None:
    """Refuse non-brief writes to the user task file once a mirror exists (TASK-092 ST-3).

    ``bugfixer mirror --brief-report`` is a CLI verb (shell), not a Write/StrReplace into the
    user file by the agent — those tool writes are what this refuses.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.
        ledger: Active ledger (often already the mirror).

    Returns:
        Refusal text, or ``None`` when the write may proceed.
    """
    if tool in _SHELL_TOOLS:
        return None
    raw = args.get("path") or args.get("file_path") or args.get("target_file")
    if not isinstance(raw, str) or not raw.strip():
        return None
    target = Path(raw.strip().strip("\"'`")).expanduser()
    if not target.is_absolute():
        target = _project_of(ledger) / target
    try:
        target = target.resolve()
    except OSError:
        return None
    if ".dg_bug_fixer" in target.parts:
        return None
    if not re.match(r"TASK-[\d.]+", target.stem, re.IGNORECASE):
        return None
    mirror_module = _mirror_module()
    task_id = mirror_module.task_id_of(target)
    root = mirror_module.mirror_root(mirror_module._project_of(target), task_id)
    main = root / "main.md"
    if not main.is_file():
        return None
    source = root / ".source.json"
    if source.is_file():
        try:
            recorded = json.loads(source.read_text(encoding="utf-8")).get("path")
        except (OSError, json.JSONDecodeError):
            recorded = None
        if recorded and Path(str(recorded)).expanduser().resolve() != target:
            return None
    return (
        f"the run's ledger is the mirror at {main}; do not rewrite the user task file "
        f"({target.name}). Rule (TASK-092 ST-3 / SKILL Task file structure): phases 1–5 write "
        f"only under `.dg_bug_fixer/tasks/{task_id}/`. "
        f"Fix: `bugfixer mirror {target} --brief-report --subtask ST-k --verdict \"…\" "
        f"--full-report {main.parent}/ST-k-<slug>.md`."
    )


def _is_existing_mirror_maintenance_target(
    args: dict[str, Any], ledger: Path
) -> bool:
    """Allow bookkeeping writes inside the active mirror after a partial handoff.

    The terminal status still closes the user task and all production files.  An existing mirror
    remains the only place where the operator can record research findings or add a sibling
    subtask without creating a second mirror.

    Args:
        args: Tool arguments containing the target path.
        ledger: Active mirror ``main.md``.

    Returns:
        ``True`` for ``main.md`` or an ``ST-*.md`` file beside the active mirror.
    """
    raw = _target_path(args)
    if not raw:
        return False
    target = Path(raw.strip().strip("\"'`")).expanduser()
    if not target.is_absolute():
        target = _project_of(ledger) / target
    try:
        target = target.resolve()
        active = ledger.resolve()
    except OSError:
        return False
    if active.name != "main.md" or ".dg_bug_fixer" not in active.parts:
        return False
    mirror_marker = active.parts.index(".dg_bug_fixer")
    if (
        len(active.parts) <= mirror_marker + 2
        or active.parts[mirror_marker + 1] != "tasks"
        or not (active.parent / ".source.json").is_file()
    ):
        return False
    if target.parent != active.parent:
        return False
    return target.name == "main.md" or re.fullmatch(
        r"ST-[\w.]+(?:-[\w-]+)?\.md", target.name, re.IGNORECASE
    ) is not None


def discover_ledger(root: Path, *, dev_plugin: bool = False) -> Path | None:
    """Locate the ledger from the project contract, without an explicit path.

    Two failures, two different pieces of advice, because the fixes differ:

    * no contract anywhere above ``root`` → :class:`ContractMissingError`: the plugin has
      nothing to work from, so it asks for `bugfixer init`;
    * a contract that names no usable pattern, matches nothing, or matches several equally new
      files → :class:`LedgerNotFoundError`: the contract exists, and it is incomplete or
      ambiguous.

    ``None`` is not returned: a plugin whose job is to constrain the agent cannot constrain it
    without being told what to constrain (spec §0, §6 phase 0).

    Args:
        root: Directory to start from (usually the project root).
        dev_plugin: Explicit operator consent to work on the plugin's own gate. With it a
            terminal ledger stays active instead of failing closed — the flag is meant to let
            the agent inspect, version and commit the plugin even when no run is open.

    Returns:
        The newest file matching the contract's ``Task/bug file:`` pattern, excluding ledgers whose
        header declares them retired.

    Raises:
        ContractMissingError: When there is no contract at or above ``root``.
        LedgerNotFoundError: When a contract exists but yields no single ledger.
    """
    contract = _find_contract(root)
    if contract is None:
        raise ContractMissingError(
            f"no {CONTRACT_NAME_HINT} at or above {root}. Without it the agent would not know "
            "the test command, where findings go, or what this project forbids, so no run can "
            "start. Run `bugfixer init` to write a starting contract, fill in its `<…>` "
            "placeholders, then confirm with `bugfixer doctor`."
        )
    pattern = _contract_ledger_pattern(contract)
    if not pattern:
        raise LedgerNotFoundError(
            f"{contract} declares a run but names no usable ledger. Add a line "
            "`Task/bug file: <path or glob>`, for example `Task/bug file: tasks/TASK-*.md`, "
            "then verify with the installed skill's `bin/bugfixer doctor` entry point."
        )

    try:
        selected = active_ledger_module.read(root)
    except active_ledger_module.ActiveLedgerError as error:
        raise LedgerNotFoundError(str(error)) from error
    if selected is not None:
        selected_text = selected.read_text(encoding="utf-8", errors="replace")
        if ledger_is_retired(selected_text):
            raise LedgerNotFoundError(
                f"the selected ledger {selected} is retired; choose an active task with "
                "`bugfixer select <path>`"
            )
        if not dev_plugin and effective_status(selected, selected_text) in {
            "DONE",
            "PARTIAL",
            "LIMIT_REACHED",
            "BLOCKED",
        }:
            raise LedgerNotFoundError(
                f"the selected ledger {selected} is terminal; choose an active task with "
                "`bugfixer select <path>`"
            )
        preferred = _mirror_ledger_if_present(selected, project_root=root)
        return preferred if preferred is not None else selected

    matches: list[Path] = []
    for base in (root, contract.parent):
        matches.extend(sorted(base.glob(pattern)))
    # The same file can be matched twice (root and the contract's directory coincide);
    # dedupe by resolved path, or the mtime tie-break below would see a false tie.
    files = sorted({match.resolve() for match in matches if match.is_file()})
    if not files:
        raise LedgerNotFoundError(
            f"{contract} points at `{pattern}`, which matches no file under {root}. Either the "
            "task file does not exist yet — create it, because the ledger is where the work is "
            "recorded — or the pattern is wrong. `bugfixer doctor` reports the pattern the gate "
            "actually reads."
        )
    # A retired ledger is not a run (F33): marking it retired touches the file, so without this
    # filter the act of closing a task promotes it to the file the gate polices.
    terminal = {"DONE", "PARTIAL", "LIMIT_REACHED", "BLOCKED"}
    live: list[Path] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if ledger_is_retired(text):
            continue
        if not dev_plugin and effective_status(path, text) in terminal:
            continue
        live.append(path)
    if not live:
        raise LedgerNotFoundError(
            f"every file matching `{pattern}` declares itself retired ({len(files)} file(s)), so "
            "there is no run to police. Start the ledger for the work you are doing: the gate "
            "cannot tell which bug is being fixed from a closed task."
        )
    newest = max(live, key=lambda match: match.stat().st_mtime)
    # Two *different* files with the same mtime cannot be ordered; picking one would
    # attach the run to the wrong bug.
    tied = [match for match in live if match.stat().st_mtime == newest.stat().st_mtime]
    if len(tied) > 1:
        names = ", ".join(sorted(match.name for match in tied))
        raise LedgerNotFoundError(
            f"`{pattern}` matches several files with the same timestamp ({names}), so the gate "
            "cannot tell which bug is being fixed. Touch the one you are working on so it is "
            "newest, or name it explicitly with `--ledger <path>`."
        )
    # TASK-092 ST-3: when a mirror exists for this task id, the run's ledger is the mirror.
    preferred = _mirror_ledger_if_present(newest, project_root=root)
    return preferred if preferred is not None else newest


def _find_contract(root: Path) -> Path | None:
    """Find ``bug-fixer.project.md`` at or above ``root``.

    Args:
        root: Directory to start from.

    Returns:
        Contract path, or ``None``.
    """
    current = root
    for _ in range(_CONTRACT_SEARCH_DEPTH):
        candidate = current / "bug-fixer.project.md"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def _contract_ledger_pattern(contract: Path) -> str:
    """Read the ledger pattern from a contract.

    Args:
        contract: Contract file.

    Returns:
        A glob pattern, or empty when the field is missing or unreadable.
    """
    text = contract.read_text(encoding="utf-8", errors="replace")
    match = re.search(
        r"^[ \t>*-]*(?:Task/bug file|Ledger)[ \t]*:[ \t]*(.+)$", text, re.MULTILINE | re.IGNORECASE
    )
    if match is None:
        return ""
    raw = match.group(1).strip().strip("`").strip()
    # The template documents alternatives as `a | b | c`; the first is the convention
    # to try, and the rest are for projects that keep tasks elsewhere.
    for option in raw.split("|"):
        candidate = option.strip().strip("`").strip()
        if candidate and any(char in candidate for char in "*?["):
            return candidate
    for option in raw.split("|"):
        candidate = option.strip().strip("`").strip()
        if candidate and candidate.endswith(".md"):
            return candidate
    return ""


def journal_status(ledger: Path) -> str | None:
    """The status the journal records, or ``None`` when it records none.

    §5.4 and invariant 34 make the journal the state. The distinction this function exists for is
    between *no record* and *a record saying RUNNING*: :func:`bugfixer_journal.state_of` answers
    ``RUNNING`` for both, and treating an absent journal as "open" would let a run shed its ban by
    deleting a line from a file it is not allowed to write.

    Args:
        ledger: Task file the run works on.

    Returns:
        The last recorded status, or ``None`` when no `status`/`end` record exists — including when
        the journal is absent, which §5.4 calls an unstarted run and is not a claim about status.

    Raises:
        SystemExit: When the journal is unreadable; the gate must not guess a status.
    """
    try:
        events = journal.read_events(ledger)
    except journal.JournalError as exc:
        _fail_closed(str(exc))
        raise  # unreachable; _fail_closed exits
    recorded = [
        str(record["status"])
        for record in events
        if record.get("event") in {"status", "end"} and record.get("status")
    ]
    return recorded[-1].upper() if recorded else None


def effective_status(ledger: Path, ledger_text: str) -> str:
    """The run's status: the journal's record when there is one, else the ledger's own line.

    The two used to disagree, and the disagreement was a lockout (TASK-086 ST-27 F2, measured
    2026-11-29): the write ban read the `STATUS:` line, ``bugfixer state … status RUNNING`` wrote only
    a journal record, and the line itself could not be corrected because every write was refused. The
    documented way back changed a value nothing consulted.

    The fallback is not a hole. A ledger that never called the CLI has no status record, so its line
    still decides — which is what keeps the ban on a `DONE` written without the automaton. An
    `UNREADABLE` line is refused whatever the journal says (invariant 15): a ledger carrying a status
    the gate cannot parse is a broken record, not a decided one.

    Args:
        ledger: Task file the run works on.
        ledger_text: Its contents, already read.

    Returns:
        ``DONE``, ``PARTIAL``, ``LIMIT_REACHED``, ``BLOCKED`` or ``RUNNING``.
    """
    declared = read_status(ledger_text)
    if declared == "UNREADABLE":
        return declared
    recorded = journal_status(ledger)
    return recorded or declared


def read_status(ledger_text: str) -> str:
    """Read the run status from a dedicated status line in the ledger.

    Only a line that *starts* with ``STATUS:`` (optionally after list or quote
    markers) counts. Prose that mentions the marker must not be mistaken for this
    run's status: TASK-078 says "STATUS: BLOCKED" inside its own rules table, and
    reading that as a live status would block a finished task forever.

    ``PARTIAL`` is terminal for the automaton in 3.0: the experience lives in
    ``## Remaining`` and in the refuted hypotheses, so the next attempt is a new
    task that reads this one. Writes are still denied — a partial run is finished.

    Args:
        ledger_text: Full ledger contents.

    Returns:
        ``BLOCKED`` if any status line says so, else ``LIMIT_REACHED``, ``DONE``,
        ``PARTIAL``, else ``RUNNING``. ``UNREADABLE`` when a status line exists but
        carries a word the gate does not know — invariant 15: an unknown status is
        denied, not read as ``RUNNING``.
    """
    known = {"BLOCKED", "LIMIT_REACHED", "DONE", "PARTIAL", "RUNNING"}
    found: set[str] = set()
    for match in re.finditer(
        r"^[ \t>*_-]{0,8}STATUS:[ \t]*([A-Za-z_-]+)", ledger_text, re.MULTILINE
    ):
        word = match.group(1).upper()
        if word not in known:
            return "UNREADABLE"
        found.add(word)
    for status in ("BLOCKED", "LIMIT_REACHED", "DONE", "PARTIAL"):
        if status in found:
            return status
    return "RUNNING"


# --- ledger readers (v3) -----------------------------------------------------


def _block_body(text: str, start: int) -> str:
    """Slice a ``###`` block from its heading to the next level-2/3 heading.

    Args:
        text: Full ledger contents.
        start: Offset of the block heading.

    Returns:
        Block text, heading included.
    """
    end = _BLOCK_END_RE.search(text, start + 1)
    return text[start : end.start() if end else len(text)]


def _fields(block: str) -> dict[str, str]:
    """Read a block's ``| Field | Value |`` table.

    Args:
        block: Block text.

    Returns:
        Lowercased field name to value. First occurrence wins, so a later duplicate
        cannot silently override the field a reader already used.
    """
    fields: dict[str, str] = {}
    for name, value in _TABLE_ROW_RE.findall(block):
        key = name.strip().lower()
        if key in {"field", "value"} or set(key) <= {"-", ":"}:
            continue
        fields.setdefault(key, value.strip())
    return fields


def _records_section(block: str) -> str:
    """Slice the ``#### Records`` list out of a hypothesis block.

    Args:
        block: Hypothesis block text.

    Returns:
        Text after the ``#### Records`` heading, or empty when absent.
    """
    match = re.search(r"^####\s+Records\s*$", block, re.MULTILINE)
    if match is None:
        return ""
    tail = block[match.end() :]
    next_heading = re.search(r"^#{2,4}\s", tail, re.MULTILINE)
    return tail[: next_heading.start()] if next_heading else tail


def _record_links(block: str) -> list[RecordLink]:
    """Parse the ``#### Records`` bullets of a hypothesis block.

    Args:
        block: Hypothesis block text.

    Returns:
        Links in file order, which is the order the verdicts happened in.
    """
    return [
        RecordLink(id=record_id, verdict=verdict.strip(), reason=reason.strip())
        for record_id, verdict, reason in _RECORD_LINK_RE.findall(_records_section(block))
    ]


def derive_status(hypothesis: Hypothesis) -> str:
    """Derive a hypothesis status from its records.

    The ``Status`` table field is a display convenience and is never the source of
    truth: a field can be edited without doing the work, a record cannot.

    ``PARTIALLY`` and ``DEGRADED`` keep the hypothesis **unchecked** (``PROPOSED``):
    a partial hit is deepened by the same hypothesis, not retired, so it stays in
    the queue.

    ``SKIPPED`` leaves the queue although nothing was probed: another hypothesis reached
    ``CONFIRMED`` and the goal is met, so a further probe would be work without a target
    (§5.1, TASK-086 ST-13). It is written as a record, so the fact that the hypothesis was
    never checked stays visible in the file.

    Args:
        hypothesis: Parsed hypothesis.

    Returns:
        ``PROPOSED``, ``CONFIRMED``, ``REFUTED``, or ``SKIPPED``.
    """
    if not hypothesis.records:
        return "PROPOSED"
    verdict = hypothesis.records[-1].verdict.upper()
    if verdict.startswith("CONFIRMED"):
        return "CONFIRMED"
    if verdict.startswith("REFUTED"):
        return "REFUTED"
    if verdict.startswith("SKIPPED"):
        return "SKIPPED"
    return "PROPOSED"


def ledger_texts(ledger: Path) -> LedgerTexts:
    """Read a ledger and its sub-files, resolving the active sub-task (spec §5.3a).

    The single place a run's texts are built, so the gate and the state CLI cannot disagree about
    which files a reader sees. The active sub-task comes from the main task's own table: `Working on:`
    is a per-run marker now, and N sub-files may each carry one.

    **The main task is opened once.** The gate runs on every tool call, so a second read of the same
    file is a cost paid on every edit of every run — measured at one redundant open per call
    (`probes/task089_plugin_overhead.py`). The table order therefore comes from the text already read,
    not from a fresh parse of the path.

    Args:
        ledger: Ledger file.

    Returns:
        The fragments plus the active sub-task id, empty when no row is open.

    Raises:
        OSError: When the ledger itself cannot be read. A missing main task is not a split ledger.
    """
    loaded = texts_module.load(ledger)
    if loaded.main.unreadable:
        # CR-46: `_read` turns OSError into an empty fragment; treating that as a new RUNNING
        # run would invent state. Fail closed the way the docstring already promised.
        raise OSError(
            f"cannot read ledger {ledger}: an unreadable main task is not an empty one"
        )
    rows = parse_subtasks(loaded.main.text)
    if not rows:
        return loaded
    in_work = [row.id for row in rows if row.marker == texts_module.IN_WORK_MARKER]
    if len(in_work) > 1:
        # The marker is the run's pointer; two of them is a refusal, carried out by `require_active`.
        return loaded.with_active("", all_closed=False).with_ambiguous(tuple(in_work))
    if in_work:
        return loaded.with_active(in_work[0], all_closed=False)
    # Any row that is not closed is open — `⬜` and `⚠️` alike. Naming markers here was the defect: `⚠️` is
    # two code points and an enumeration of two spellings silently excluded it, so a table open only at
    # `⚠️` resolved nothing (`probes/phase6_single_marker_set.py`).
    open_rows = [row for row in rows if not row.closed]
    if open_rows:
        return loaded.with_active(open_rows[0].id, all_closed=False)
    return loaded.with_active("", all_closed=True)


def _fragments(source: "str | LedgerTexts | Fragment") -> tuple[Fragment, ...]:
    """Every text a reader must scan.

    One adapter, so a `str` — what every caller written before the split passes — stays legal and
    is read by the same code as a split ledger. A single :class:`Fragment` is also accepted: a reader
    that has already narrowed its scope to one file passes that file, not a fake ledger.

    Args:
        source: Ledger contents, the multi-file object, or one fragment.

    Returns:
        Fragments in reading order.
    """
    if isinstance(source, Fragment):
        return (source,)
    return texts_module.fragments(source)


def _joined(source: "str | LedgerTexts | Fragment") -> str:
    """Every fragment as one text, for the rules that are about "somewhere in the run".

    Args:
        source: Ledger contents, the multi-file object, or one fragment.

    Returns:
        Fragments joined by a blank line.
    """
    return "\n\n".join(fragment.text for fragment in _fragments(source))


def parse_hypotheses(text: str | LedgerTexts) -> dict[str, Hypothesis]:
    """Parse every ``### H<n> — …`` block in the run.

    One parser for ``H0`` and ``H1…Hn``: a second format would drift from the
    first, and ``H0`` is not special enough to earn one.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypothesis id to parsed hypothesis. Duplicate ids keep the first block and
        are reported by the caller, not silently merged.
    """
    hypotheses: dict[str, Hypothesis] = {}
    for fragment in _fragments(text):
        for match in _HYPOTHESIS_HEADING_RE.finditer(fragment.text):
            hyp_id = match.group(1)
            block = _block_body(fragment.text, match.start())
            fields = _fields(block)
            raw_rank = fields.get("rank", "")
            rank = int(raw_rank) if raw_rank.isdigit() else 0
            draft = Hypothesis(
                id=hyp_id,
                assertion=match.group(2).strip(),
                rank=rank,
                status="PROPOSED",
                declared_status=fields.get("status", ""),
                proposed=fields.get("proposed", ""),
                origin=fields.get("origin", ""),
                mechanism=fields.get("mechanism", ""),
                prediction=fields.get("prediction", ""),
                discriminator=fields.get("discriminator", ""),
                records=_record_links(block),
            )
            hypotheses.setdefault(
                hyp_id, replace(draft, status=derive_status(draft))
            )
    return hypotheses


def parse_records(text: str | LedgerTexts) -> list[Record]:
    """Parse every ``### F<n> — …`` block in the run.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Records in reading order: the main task, then sub-files as its table lists them.
    """
    records: list[Record] = []
    for fragment in _fragments(text):
        for match in _RECORD_HEADING_RE.finditer(fragment.text):
            block = _block_body(fragment.text, match.start())
            fields = _fields(block)
            records.append(
                Record(
                    id=match.group(1),
                    title=match.group(2).strip(),
                    kind=fields.get("kind", "").lower(),
                    scope=fields.get("scope", ""),
                    responds_to=fields.get("responds to", ""),
                    supersedes=fields.get("supersedes", ""),
                    outcome=fields.get("outcome", ""),
                    body=block,
                    source=fragment.label if fragment.path is not None else "",
                )
            )
    return records


def count_attempts(text: str | LedgerTexts) -> int:
    """Count probes that reached a code change, honouring an operator reset.

    A split run keeps `Attempt <k> consumed` in the sub-file of the subtask that consumed it, so the
    counter is the sum over the run. `Counter reset:` stays in the main task (§5.3a): it belongs to
    the run, not to a subtask.

    **What a reset voids.** An attempt inside the file of a **closed** subtask was paid before the
    reset by definition — the subtask is finished. An attempt in an open sub-file may have been paid
    after it, so it still counts. Without that rule a reset would either clear work the operator
    asked to clear or silently forgive the newest overrun.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Number of ``Attempt <k> consumed`` lines the cap still counts.

    Raises:
        CounterResetError: When any reset line is not the strict operator form.
            A reset the operator did not authorize would make the cap decorative.
    """
    joined = _joined(text)
    # A reset **quoted** is not a reset applied: the line says it is an example (`the form is …`, or the
    # phrase sits inside backticks). Without this, writing a finding about the rule voided the counter as a
    # side effect of being written down (TASK-090 CR-24) — the documentation of a rule satisfying the rule.
    def _quoted(match: re.Match[str]) -> bool:
        start = joined.rfind("\n", 0, match.start()) + 1
        line = joined[start : match.end()]
        return "`" in line or "the form is" in line.lower()

    resets = [match for match in _COUNTER_RESET_ANY_RE.finditer(joined) if not _quoted(match)]
    authorized = [match for match in _COUNTER_RESET_RE.finditer(joined) if not _quoted(match)]
    if len(resets) != len(authorized):
        raise CounterResetError(
            "a `Counter reset:` line is missing its authorization. Only the operator may "
            "reset the counter, and the line must read "
            "`Counter reset: A -> 0 (by operator: <reason>)`. An agent-written reset is "
            "not a reset."
        )
    if not authorized:
        return len(_ATTEMPT_RE.findall(joined))
    if not isinstance(text, LedgerTexts):
        return len(_ATTEMPT_RE.findall(joined[authorized[-1].end() :]))
    main_resets = list(_COUNTER_RESET_RE.finditer(text.main.text))
    if len(main_resets) != len(authorized):
        raise CounterResetError(
            "`Counter reset:` is written outside the main task. The `A` counter belongs to the "
            "run, not to a subtask, so the reset has one legal place: the main task file (§5.3a)."
        )
    # Split run: the reset voids the main task's attempts before it and every closed subtask's.
    total = len(_ATTEMPT_RE.findall(text.main.text[main_resets[-1].end() :]))
    for fragment in text.subfiles:
        if _closed_subtask(text, fragment):
            continue
        total += len(_ATTEMPT_RE.findall(fragment.text))
    return total


def _closed_subtask(text: LedgerTexts, fragment: Fragment) -> bool:
    """Whether a sub-file belongs to a subtask the main task's table marks closed.

    Args:
        text: The run's fragments.
        fragment: Sub-file in question.

    Returns:
        ``True`` when its subtask row carries `✅`, `⏭` or `❌`.
    """
    subtask = texts_module.subtask_id_of(Path(fragment.label))
    if not subtask:
        return False
    return any(
        row.id == subtask and row.closed for row in parse_subtasks(text.main.text)
    )


#: The phase-2 filter is a property of the **record format**, and the record format's marker patterns are
#: owned by the state machine (the module the edges read them from). Delegated, not restated: a filter with its
#: own copy of four field rows is the regex Q3 rejects. `_state_module` is loaded lazily because that module
#: imports this one.
def phase2_line_classes() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """The line classes the phase-2 filter keeps, by name.

    Returns:
        ``(name, pattern)`` pairs, from the one owner in `bugfixer_gate_state`.
    """
    return _state_module().phase2_line_classes()


def literal_marker_names() -> list[str]:
    """The names of the marker classes, without the format's own.

    Returns:
        Names, in declaration order.
    """
    return [name for name, _pattern in _state_module().LITERAL_MARKERS]


def _state_module() -> ModuleType:
    """The state machine module, loaded once by path.

    Loaded lazily because the state module imports *this* one: a top-level import would be a cycle, and the two
    genuinely need each other's answers.

    Returns:
        The loaded :mod:`bugfixer_gate_state` module.
    """
    global _STATE_MODULE
    if _STATE_MODULE is None:
        path = _HERE / "bugfixer_gate_state.py"
        spec = importlib.util.spec_from_file_location("bugfixer_gate_state_markers", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _STATE_MODULE = module
    return _STATE_MODULE


_STATE_MODULE: ModuleType | None = None


def distill_phase2(text: "str | LedgerTexts") -> str:
    """The text phase 2 decides from: the main task whole, every sub-file reduced to its format.

    Phase 2 reads two things — the attempt count and the last verdict — and neither is prose. What the filter
    keeps is every line class the record format defines, which is more than those two on purpose: the same
    phase has to leave the table able to answer `FIRST_GUESS` and `PROVEN` afterwards, and a filter that made
    the next edge impossible would save tokens and cost a phase (ST-6 Q3, measured).

    **Reading is not optional, and it happens first.** An unreadable sub-file is refused here with the file
    named, before any reduction: `ledger_texts._read` returns an empty fragment for a file it cannot open, and
    an empty fragment answers `ALREADY_TRIED` with "no attempt yet" — the exact re-probe the guard exists to
    prevent (ST-6 Q4).

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        One string: the main task's text, then each sub-file's reduced text, in reading order.

    Raises:
        UnreadableSubtaskError: When a sub-file exists and could not be read.
        NoOpenSubtaskError: When the ledger is split and no row is open — a finished task is not an empty one.
        AmbiguousSubtaskError: When more than one row claims to be in work.
    """
    if isinstance(text, str):
        return text
    if not text.is_split:
        # An inline ledger has no sub-files: the whole text is the read, unchanged (ST-6 Q4).
        return text.main.text
    for fragment in text.subfiles:
        if fragment.unreadable:
            raise UnreadableSubtaskError(
                f"cannot read the sub-task file {fragment.label} ({fragment.path}), so phase 2 cannot "
                "tell which hypotheses were already paid for. An unreadable file is not an empty one: "
                "fix its permissions or remove it from the task folder. Deciding from an empty read "
                "would send the run to re-probe a hypothesis that was already paid for."
            )
    text.require_active()
    narrow = _state_module().route_record_text
    parts = [text.main.text]
    parts.extend(narrow(fragment.text) for fragment in text.subfiles)
    return "\n\n".join(part for part in parts if part.strip())


def distill_phase4(text: "str | LedgerTexts") -> str:
    """The text a working read needs: the main task whole, and the **active** subtask's file in full.

    The operator's point of 2026-11-30 03:19: *«мы на каждом прогоне фазы 4 должны читать вместо всех задач и
    подзадач только выбранную подзадачу»*. Nothing is filtered here — a working read needs the prose it is
    working on — the saving is the files the run does **not** open.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        One string: the main task, then the active sub-file.

    Raises:
        UnreadableSubtaskError: When the active sub-file could not be read.
        NoOpenSubtaskError: When the ledger is split and no row is open.
        AmbiguousSubtaskError: When more than one row claims to be in work.
    """
    if isinstance(text, str):
        return text
    if not text.is_split:
        return text.main.text
    active = text.require_active()
    if active.unreadable:
        raise UnreadableSubtaskError(
            f"cannot read the sub-task file {active.label} ({active.path}), which is the one this run "
            "works on. Fix its permissions or remove it from the task folder — a working read of an "
            "empty file would say the subtask has no work."
        )
    return f"{text.main.text}\n\n{active.text}"


def distill_phase5(text: "str | LedgerTexts") -> str:
    """The text the decision needs: the main task whole, and every sub-file's **record blocks**, whole.

    Measured (`probes/st7_plans_by_phase.py`, ten record-carrying files): **77%** of a ledger is prose outside a
    record, and **zero** evidence lines sit outside a record — so a plan that also carried orphan `ФАКТ` lines
    costs the same and is kept as free insurance.

    **Only sub-files that carry work are read** — the operator's refinement of 2026-11-30 04:01: *«нет смысла
    читать подзадачи, по которым даже работа еще не проведена»*. The rule is keyed on the content and **not** on
    the marker, because `closed` alone is wrong: when `PROVEN` fires the `CONFIRMED` probe is in the **active**
    sub-file, which is not closed yet. Measured on a stand built for the distinction, a closed-only plan reported
    the previous `REFUTED` verdict and would have refused a green run
    (`probes/st7_phase5_closed_only.py`, `rc=0`).

    What it keeps that the phase-2 filter drops: the **results-table rows**, because the report quotes numbers,
    and the prose *inside* a record, because it is the reasoning the verdict rests on.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        One string: the main task, then each sub-file that has records, in reading order.

    Raises:
        UnreadableSubtaskError: When a sub-file exists and could not be read.
    """
    if isinstance(text, str):
        return text
    if not text.is_split:
        return text.main.text
    for fragment in text.subfiles:
        if fragment.unreadable:
            raise UnreadableSubtaskError(
                f"cannot read the sub-task file {fragment.label} ({fragment.path}), so the decision "
                "cannot see whether its evidence is there. An unreadable file is not a file without "
                "evidence: fix its permissions or remove it from the task folder."
            )
    # **No active subtask is required here, and that is the difference from `phase4`.** A run that found the
    # cause on ST-2 of five closes every remaining row `⏭`, so it reaches phase 5 with **no open row** — and a
    # plan that demanded one would refuse exactly the run it was written for, with advice to mark a finished
    # row `⬜` (measured: `probes/st7_early_finish.py`). `phase4` works on one subtask, so it does need the
    # marker; this phase reads what was done, and "was done" is a property of the content.
    state = _state_module()
    blocks = state.record_blocks
    parts = [text.main.text]
    # **Only the sub-files where work was done.** A queued or skipped subtask's file has no record, so reading it
    # buys nothing — the operator's rule of 2026-11-30 04:01. The rule is keyed on the *content* and not on the
    # marker: `closed` alone is wrong, because when `PROVEN` fires the `CONFIRMED` probe is in the **active**
    # subtask, which is not closed yet (measured: a closed-only plan reported the previous `REFUTED` verdict —
    # `probes/st7_phase5_closed_only.py`). And "no open row at all" is the early-finish case, which must read.
    for fragment in text.subfiles:
        filtered = blocks(fragment.text)
        if filtered:
            parts.append(filtered)
    return "\n\n".join(part for part in parts if part.strip())


def count_rechecks(text: str, hypothesis: str) -> int:
    """Count re-runs of one hypothesis's target tests.

    Args:
        text: Full ledger contents.
        hypothesis: Hypothesis id, e.g. ``"H1"``.

    Returns:
        Highest ``Recheck H<n> #<k>`` number for that hypothesis, or ``0``.
    """
    numbers = [
        int(number)
        for hyp, number in _RECHECK_RE.findall(text)
        if hyp.upper() == hypothesis.upper()
    ]
    return max(numbers) if numbers else 0


def active_hypothesis(text: str | LedgerTexts) -> str:
    """Read the ``Working on: H<n>`` pointer of the run.

    `Working on:` is a **per-run** marker since §5.3a made a subtask a file: N sub-files may each
    carry one, and they are not a contradiction — the run works on one subtask at a time. The marker
    that counts is the one in the active subtask's file, chosen by the main task's own table. Two
    markers in that one file are still ambiguous, because the marker is moved by rewriting it.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypothesis id, or empty when no marker is present.

    Raises:
        AmbiguousMarkerError: When the active sub-file carries more than one marker line.
        NoOpenSubtaskError: When the table exists and no row is open, so no sub-file is live.
    """
    if isinstance(text, LedgerTexts) and text.is_split:
        fragment = text.require_active()
        markers = _WORKING_ON_RE.findall(fragment.text)
        if len(markers) > 1:
            raise AmbiguousMarkerError(
                f"{fragment.label} has more than one `Working on:` line ("
                + ", ".join(markers)
                + "). Rewrite the single marker instead of appending a second one, so an "
                "edit cannot be attributed to the wrong hypothesis."
            )
        return markers[0] if markers else ""
    markers = _WORKING_ON_RE.findall(_joined(text))
    if len(markers) > 1:
        raise AmbiguousMarkerError(
            "the ledger has more than one `Working on:` line ("
            + ", ".join(markers)
            + "). Rewrite the single marker instead of appending a second one, so an "
            "edit cannot be attributed to the wrong hypothesis."
        )
    return markers[0] if markers else ""


def count_hypotheses(text: str | LedgerTexts) -> int:
    """Count ``### H<n>`` blocks.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Number of hypothesis headings, duplicates included.
    """
    return sum(len(_HYPOTHESIS_HEADING_RE.findall(fragment.text)) for fragment in _fragments(text))


def unchecked_hypotheses(text: str | LedgerTexts) -> list[Hypothesis]:
    """List hypotheses that still need a probe, ordered by ``Rank``.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypotheses whose derived status is ``PROPOSED`` (including a partial hit that
        must be deepened), sorted by rank then id.
    """
    parsed = parse_hypotheses(text).values()
    return sorted(
        (hypothesis for hypothesis in parsed if hypothesis.status in {"PROPOSED"}),
        key=lambda hypothesis: (hypothesis.rank, hypothesis.id),
    )


def table_form_attempt(text: str | LedgerTexts) -> bool:
    """Whether the ledger writes an attempt or recheck as a table row.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        ``True`` when the rejected table form is present.
    """
    joined = _joined(text)
    return bool(_TABLE_ATTEMPT_RE.search(joined) or _TABLE_RECHECK_RE.search(joined))


def checked_hypotheses(text: str | LedgerTexts) -> list[Hypothesis]:
    """List hypotheses that already have a verdict.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypotheses whose derived status is not ``PROPOSED``, sorted by rank.
    """
    return sorted(
        (hypothesis for hypothesis in parse_hypotheses(text).values() if hypothesis.status != "PROPOSED"),
        key=lambda hypothesis: (hypothesis.rank, hypothesis.id),
    )


def numbering_problems(text: str | LedgerTexts) -> list[str]:
    """Refuse record and hypothesis numbers that mean two things or skip one.

    §5.3a makes `### F<n>` numbers continuous across the main task and every sub-file, so that
    `Responds to | F7` points at one block. A number written in two files, or a gap where a block was
    deleted, breaks that: the first makes a pointer ambiguous, the second hides that a refuted
    hypothesis was removed rather than kept.

    Separate from :func:`counter_problems` on purpose — that one is about `Attempt` and `Recheck`
    numbering, which belong to one counter, and a caller that reports one kind of problem should not
    have to filter the other's out.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Refusals naming both files and the number, in the order they were found.
    """
    problems: list[str] = []
    problems.extend(_duplicate_numbers(_fragments(text), _RECORD_HEADING_RE, "F"))
    problems.extend(_duplicate_numbers(_fragments(text), _HYPOTHESIS_HEADING_RE, "H"))
    problems.extend(_sequence_gaps(text, _fragments(text), _RECORD_HEADING_RE, "F"))
    problems.extend(_sequence_gaps(text, _fragments(text), _HYPOTHESIS_HEADING_RE, "H"))
    return problems


#: A record heading with a numeric id. `F33.1` is a sub-record of `F33` and is exempt from the
#: sequence: it is a note on a record, not a record of its own (measured in `TASK-086/ST-24`).
_PLAIN_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"^([FH])(\d+)$")


def _duplicate_numbers(
    fragments: tuple[Fragment, ...], pattern: re.Pattern[str], letter: str
) -> list[str]:
    """Find one number written into two fragments.

    Args:
        fragments: Texts to scan.
        pattern: Heading pattern whose first group is the id.
        letter: ``"F"`` or ``"H"``, for the message.

    Returns:
        One refusal per duplicated id, naming both files.
    """
    seen: dict[str, str] = {}
    problems: list[str] = []
    for fragment in fragments:
        for match in pattern.finditer(fragment.text):
            record_id = match.group(1)
            if not _PLAIN_NUMBER_RE.match(record_id):
                continue
            previous = seen.get(record_id)
            if previous is None:
                seen[record_id] = fragment.label
                continue
            if previous == fragment.label:
                # CR-44: same-file duplicates were skipped because `count_hypotheses` reports a
                # count for `H`, but `### F<n>` has no equivalent refusal — two `F1` blocks made
                # `Responds to | F1` point at two records with no gate message.
                problems.append(
                    f"`{record_id}` is written twice in {fragment.label}. "
                    "Numbers run once through the whole run: a second block with the same id makes "
                    f"`Responds to | {record_id}` point at two different records (§5.3a)."
                )
                continue
            problems.append(
                f"`{record_id}` is written in both {previous} and {fragment.label}. "
                "Numbers run once through the whole run: a second block with the same id makes "
                f"`Responds to | {record_id}` point at two different records (§5.3a)."
            )
            seen[record_id] = fragment.label
    return problems


def _sequence_gaps(
    text: str | LedgerTexts, fragments: tuple[Fragment, ...], pattern: re.Pattern[str], letter: str
) -> list[str]:
    """Find the first gap in a number sequence.

    A split run may legitimately start above `1` in a sub-file — the numbers continue from the main
    task — so the sequence is checked over the whole run, in reading order.

    Args:
        text: The original source, for the inline case.
        fragments: Texts to scan.
        pattern: Heading pattern whose first group is the id.
        letter: ``"F"`` or ``"H"``, for the message.

    Returns:
        One refusal for the first gap, or an empty list.
    """
    numbers = [
        int(match.group(1)[1:])
        for fragment in fragments
        for match in pattern.finditer(fragment.text)
        if _PLAIN_NUMBER_RE.match(match.group(1))
    ]
    if not numbers:
        return []
    # The sequence starts wherever the run chose to: a ledger whose first block is `F2` because
    # `F1` was written in an earlier task is legitimate, and refusing it would make the reader
    # stricter than §5.3a, which requires continuity and uniqueness rather than a starting point.
    # What must not happen is a hole: `F1`, `F3` means `F2` was deleted.
    expected = min(numbers)
    for number in sorted(set(numbers)):
        if number != expected:
            where = "the run" if isinstance(text, LedgerTexts) else INLINE_LABEL
            return [
                f"`{letter}{expected}` is missing from {where}, and the numbers run without gaps. "
                "A gap means a block was deleted: a removed hypothesis hides the refutation that "
                "made it wrong, and a removed record breaks every `Responds to` that pointed at it."
            ]
        expected += 1
    return []


def counter_problems(text: str | LedgerTexts) -> list[str]:
    """Validate attempt, recheck and hypothesis numbering.

    Numbering is a real signal: ``Attempt`` ``{1..n}`` with a gap means a line was
    deleted, and an attempt count that cannot be trusted makes every cap
    meaningless. ``Recheck`` is per hypothesis and does not touch ``A``: fixing a
    broken test is repairing the instrument, not new work.

    A split run keeps its attempts in the sub-file that consumed them, so the sequence is read over
    the whole run in reading order — main task first, then sub-files as the table lists them.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Refusals, in the order the ledger should fix them. Empty when numbering is
        sound.
    """
    problems: list[str] = []

    try:
        count_attempts(text)  # raises on an unauthorized reset
    except CounterResetError as exc:
        problems.append(str(exc))
        return problems

    joined = _joined(text)
    reset_at = [match.end() for match in _COUNTER_RESET_RE.finditer(joined)]
    start = reset_at[-1] if reset_at else 0
    attempts = [int(number) for number in _ATTEMPT_RE.findall(joined[start:])]
    expected = 1
    for number in attempts:
        if number != expected:
            problems.append(
                f"Attempt numbering has a gap at {expected}: found `Attempt {number} consumed`. "
                "Attempts are numbered from 1 with no gaps, so a deleted line is visible."
            )
            break
        expected += 1
    total = len(attempts)
    if total > MAX_ATTEMPTS:
        problems.append(
            f"{total} attempts recorded, cap is {MAX_ATTEMPTS}. Write `STATUS: LIMIT_REACHED` "
            "with `## Report` instead of another change."
        )

    for hypothesis, numbers in _rechecks_by_hypothesis(text).items():
        expected_number = 1
        for number in numbers:
            if number != expected_number:
                problems.append(
                    f"`Recheck {hypothesis}` numbering has a gap at #{expected_number}: "
                    f"found #{number}."
                )
                break
            expected_number += 1
        highest = max(numbers)
        if highest > MAX_RECHECKS:
            problems.append(
                f"`Recheck {hypothesis} #{highest}` exceeds the limit of {MAX_RECHECKS}. "
                "Reformulate the hypothesis or admit it is not testable — repeating the same "
                "run a sixth time is not evidence."
            )

    hypotheses = count_hypotheses(text)
    if hypotheses > MAX_HYPOTHESES:
        problems.append(
            f"{hypotheses} hypotheses recorded, limit is {MAX_HYPOTHESES}. Keep the ten most "
            "probable: thirty hypotheses with none probed is not research."
        )

    for hypothesis_id in _rechecked_hypotheses(text):
        if recheck_without_probe(text, hypothesis_id):
            problems.append(
                f"`Recheck {hypothesis_id}` without a probe: there is no verdict to repeat. "
                "A recheck repairs the test after a run that did not settle the question."
            )
            break

    return problems


def _rechecks_by_hypothesis(text: str | LedgerTexts) -> dict[str, list[int]]:
    """Group recheck numbers by hypothesis, in reading order.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypothesis id to its recheck numbers.
    """
    grouped: dict[str, list[int]] = {}
    for fragment in _fragments(text):
        for hypothesis, number in _RECHECK_RE.findall(fragment.text):
            grouped.setdefault(hypothesis, []).append(int(number))
    return grouped


def _rechecked_hypotheses(text: str) -> list[str]:
    """Hypotheses named by a ``Recheck`` line, including ones with no block.

    A recheck for a hypothesis that does not exist is exactly the case worth
    reporting; iterating the parsed blocks would silently skip it.

    Args:
        text: Full ledger contents.

    Returns:
        Hypothesis ids in first-seen order.
    """
    return list(_rechecks_by_hypothesis(text))


def recheck_without_probe(text: str | LedgerTexts, hypothesis: str) -> bool:
    """Whether a hypothesis has rechecks but no probe at all.

    Args:
        text: Ledger contents, or the main task plus its sub-files.
        hypothesis: Hypothesis id.

    Returns:
        ``True`` when rechecks exist for a hypothesis that was never probed.
    """
    rechecked = any(
        hyp.upper() == hypothesis.upper() for hyp, _ in _RECHECK_RE.findall(_joined(text))
    )
    if not rechecked:
        return False
    probed = any(
        record.scope.upper() == hypothesis.upper()
        for record in parse_records(text)
        if record.kind in {"probe", "research"}
    )
    return not probed


def task_fingerprint(text: str | LedgerTexts) -> str:
    """Fingerprint of the ``## Task`` block.

    The task may legitimately be refined; ``## Clarifications`` exists for that. But
    if the task block itself now says something else, the report should say so:
    fixing a different bug than the one filed is not a detail. This is a
    **warning**, not a refusal — the operator decides whether the task was
    clarified or replaced.

    **Read from the main task only, deliberately.** §5.3a keeps `## Task` in one place, and a
    subtask file that happens to contain the heading for its own reasons must not be able to move
    the goalpost. This is the one reader the split leaves alone.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Short fingerprint, or empty when there is no ``## Task`` block.
    """
    body_text = text.main.text if isinstance(text, LedgerTexts) else text
    match = _TASK_BLOCK_RE.search(body_text)
    if match is None:
        return ""
    body = " ".join(match.group(1).split())
    if not body:
        return ""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:_TASK_FINGERPRINT_CHARS]


def task_drift(ledger: Path, text: str | LedgerTexts) -> str:
    """Compare the task fingerprint with the one recorded at run start.

    Args:
        ledger: Ledger file.
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Warning text when the task changed, else empty. The first sight of a task is
        recorded as a ``start`` record in the journal, so the baseline is the first
        version ever read and there is no second state file to keep in step.
    """
    current = task_fingerprint(text)
    if not current:
        return ""
    recorded = _recorded_fingerprint(ledger)
    if recorded is None:
        journal.append_event(
            ledger,
            event="start",
            why="first sight of the task; its text is the baseline for drift",
            task_fingerprint=current,
        )
        return ""
    if recorded != current:
        return (
            "the `## Task` block no longer matches the text this run started with. "
            "Refinements belong in `## Clarifications`; if the task itself changed, say so "
            "in the report — a correct fix for a different bug is not a fix."
        )
    return ""


def _recorded_fingerprint(ledger: Path) -> str | None:
    """The task fingerprint the run started with, if one was recorded.

    Args:
        ledger: Ledger file.

    Returns:
        Fingerprint string, or ``None`` when the journal holds no ``start`` record.
    """
    try:
        events = journal.read_events(ledger)
    except journal.JournalError as exc:
        _fail_closed(str(exc))
    for record in events:
        if record.get("event") == "start" and record.get("task_fingerprint"):
            return str(record["task_fingerprint"])
    return None


def scan_records(text: str) -> list[str]:
    """Scan every ``### F<n>`` block for secrets.

    Records are where logs and command output end up, so they are where a leaked
    value is most likely to sit — and the place the gate can actually see.

    Args:
        text: Full ledger contents.

    Returns:
        Refusal messages, one per secret found. Empty when clean.
    """
    problems: list[str] = []
    for record in parse_records(text):
        # Scanned line by line, not as one body: `Finding.start` and `.end` are offsets **inside the line**
        # the match came from, and `_is_path_finding` slices the text it is given with them. Handing it the
        # whole block made the slice land somewhere else, so the hex exemption never fired.
        for line in record.body.splitlines():
            for finding in secrets.scan(line):
                # The same exemption the journal applies: a hex digest and an ordinary path are not
                # base64 blobs, and a refuted probe has to be able to name the commit it reverted
                # (TASK-090 CR-30). Only the `base64` rule is exempt; a prefixed token never is.
                if _is_path_finding(finding, line):
                    continue
                problems.append(
                    f"secret in `{record.id}` at {secrets.describe(finding)}. Remove it: report "
                    "only whether the secret is configured (`api_key: configured`). Its value, "
                    "length, hash and prefix all help to recover it and are refused too (§10)."
                )
    return problems


#: How deep the sub-task scan descends. A sub-task lives at `tasks/TASK-<n>/ST-<k>.md`; one more
#: level covers a sub-task that grew its own folder. Bounded rather than unbounded: a runaway
#: tree under `tasks/` should not turn one hook call into a crawl of the project.
_SUBTASK_SCAN_DEPTH: Final[int] = 2

#: A sub-task row of the ledger's status table (§5.3a). The marker is the first character of the
#: status cell; everything after it is written for a human and is not parsed.
_SUBTASK_ROW_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|\s*\*{0,2}(ST-[\w.]+)\*{0,2}\s*\|([^|]*)\|([^|]*)\|([^|]*)\|", re.MULTILINE
)

#: The documented status markers (§5.3a). **One owner:** this is the module `ledger_texts` defines, imported
#: rather than restated. Two copies is how the table's two parsers drifted — measured, `⚠️` is two code points,
#: the loader's one-code-point slice dropped it, and a table open only at `⚠️` resolved no active subtask
#: (`probes/phase6_single_marker_set.py`).
SUBTASK_MARKERS: Final[frozenset[str]] = texts_module.SUBTASK_MARKERS

#: Markers that mean "the gate may treat this sub-task as closed". Everything else is open.
CLOSED_SUBTASK_MARKERS: Final[frozenset[str]] = texts_module.CLOSED_SUBTASK_MARKERS

#: The marker that says "this run is on this row now"; at most one row per ledger.
IN_WORK_MARKER: Final[str] = texts_module.IN_WORK_MARKER

#: The same two names the rest of this module already used, kept as aliases so a reader of either spelling
#: reaches the one owner.
_SUBTASK_MARKERS: Final[frozenset[str]] = SUBTASK_MARKERS
_CLOSED_SUBTASK_MARKERS: Final[frozenset[str]] = CLOSED_SUBTASK_MARKERS

#: `AmbiguousSubtaskError` and `AmbiguousMarkerError` are different questions: the first is two rows saying
#: where the run is, the second is two `Working on:` lines in one file. Both are re-exported so a caller that
#: catches one does not have to know which module defines it.
AmbiguousSubtaskError = texts_module.AmbiguousSubtaskError

#: Raised by :func:`distill_phase2` when a sub-file could not be read. Phase 2 must not decide from an empty
#: read: an empty fragment answers "no attempt yet", which is how a paid hypothesis gets re-probed.
class UnreadableSubtaskError(RuntimeError):
    """A sub-file phase 2 had to read could not be read."""

#: Markers whose meaning depends on a written reason. A skip without one is an omission.
_SUBTASK_NEEDS_REASON: Final[frozenset[str]] = frozenset({"⏭"})


@dataclass(frozen=True)
class SubtaskStatus:
    """One row of the ledger's sub-task status table (§5.3a).

    Attributes:
        id: ``ST-<k>`` as written.
        title: The sub-task's one-line description.
        marker: First token of the status cell — the only part a machine reads.
        text: The status cell after the marker, written for a human.
    """

    id: str
    title: str
    marker: str
    text: str

    @property
    def closed(self) -> bool:
        """Whether the marker says the sub-task needs nothing further."""
        return self.marker in _CLOSED_SUBTASK_MARKERS


def parse_subtasks(text: str) -> list[SubtaskStatus]:
    """Read the sub-task status table out of the ledger (§5.3a).

    The table is the only place a machine can learn whether a sub-task is finished: a status
    written in a sub-file is invisible, because sub-files are opened for secrets and ``### F<n>``
    records only. Measured on ``TASK-086``: its hypotheses and sub-tasks exist only as rows, and
    the gate saw none of them.

    A row is a status row only inside a block whose fourth cell carries a documented marker
    somewhere. ``TASK-086`` also has a table of *which invariant a change produced*, whose first
    cell is ``**ST-20**`` and whose fourth is ``52``: matching on the first cell alone read that
    table as the status table, reported ``ST-20`` twice and complained about the invariant number.

    Args:
        text: Full ledger contents.

    Returns:
        Rows in file order; empty when the ledger has no such table.
    """
    found: list[SubtaskStatus] = []
    for block in re.split(r"\n[ \t]*\n", text):
        matches = list(_SUBTASK_ROW_RE.finditer(block))
        cells = [match.group(4).strip() for match in matches]
        if not any(cell.startswith(marker) for cell in cells for marker in _SUBTASK_MARKERS):
            continue
        for match, cell in zip(matches, cells):
            if not cell or set(cell) <= {"-", ":", " "}:
                continue
            marker, _, rest = cell.partition(" ")
            found.append(
                SubtaskStatus(
                    id=match.group(1),
                    title=match.group(2).strip().strip("*"),
                    marker=marker,
                    text=rest.strip().strip("*").strip(),
                )
            )
    return found


def subtask_status_problems(text: str) -> list[str]:
    """Refuse a sub-task table whose statuses cannot be trusted.

    Two ways a table lies, both measured shapes rather than imagined ones:

    * a marker outside the documented set — the row then means nothing to a reader or a machine;
    * a row with neither a marker nor text — the sub-task is in the table but says nothing.

    A skip without a reason is checked separately, because the reason is what distinguishes a
    decision from an omission.

    Args:
        text: Full ledger contents.

    Returns:
        Refusals, in row order. Empty when every row is readable.
    """
    problems: list[str] = []
    valid = _CLOSED_SUBTASK_MARKERS | {"⚠️", "⬜"}
    for row in parse_subtasks(text):
        if row.marker not in valid:
            problems.append(
                f"`{row.id}` has status {row.marker!r}, which is not one of "
                f"{sorted(valid)}. The marker is the first character of the status cell; "
                "write `✅` (done), `⚠️` (partial), `⬜` (open), `⏭` (skipped) or `❌` (rejected), "
                "then the explanation."
            )
        elif row.marker in _SUBTASK_NEEDS_REASON and not row.text:
            problems.append(
                f"`{row.id}` is marked `⏭` without a reason. Say which sub-task or hypothesis "
                "made it unnecessary; a bare skip reads as an omission (§5.3a)."
            )
    return problems


def subtask_directory(ledger: Path) -> Path:
    """The directory a ledger's sub-tasks live in (spec §5.3a).

    The name is the task number only — `tasks/TASK-086/` for `tasks/TASK-086-…md`, not the whole
    file stem. Using the stem looked right and was wrong: the real directory was `TASK-086`, so
    the scan found nothing and reported a clean task while three sub-task files sat unread.

    Args:
        ledger: Ledger file.

    Returns:
        Path of the sub-task directory; it may not exist.
    """
    match = re.match(r"(TASK-\d+)", ledger.stem)
    name = match.group(1) if match else ledger.stem
    return ledger.parent / name


def subtask_files(ledger: Path) -> list[Path]:
    """Markdown files in the ledger's own sub-task directory, if it exists.

    Spec §5.3a puts sub-tasks at ``tasks/TASK-<n>/ST-<k>.md`` — a directory named after the task
    number, which the contract's ``tasks/TASK-*.md`` glob does not match (that is why the
    directory is used at all). Records may live there, so the secret scan must follow them.

    Args:
        ledger: Ledger file.

    Returns:
        Markdown files under the sub-task directory, sorted, empty when it is absent.
    """
    folder = subtask_directory(ledger)
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(folder.rglob("*.md")):
        relative = path.relative_to(folder)
        if len(relative.parts) > _SUBTASK_SCAN_DEPTH:
            continue
        if path.is_file():
            found.append(path)
    return found


def secret_problems(ledger: Path, text: str) -> list[str]:
    """Every secret the run would be refused for, across the ledger and its sub-task files.

    Invariant 26 covers a record wherever it is written. Splitting a task into sub-files moved
    records out of the ledger's text, and a scan of that text alone silently stopped covering
    them: measured, the same poisoned record gave one finding inside the ledger and zero after
    being moved (TASK-086, probe `check_records_scan_scope.py`).

    Args:
        ledger: Ledger file.
        text: Ledger contents, already read by the caller.

    Returns:
        Refusal messages in file order: the ledger first, then each sub-task file.
    """
    problems = scan_records(text)
    for path in subtask_files(ledger):
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # An unreadable sub-file cannot be shown to be clean; say so rather than skip it.
            problems.append(
                f"cannot read the sub-task file {path.name} to check it for secrets ({path}). "
                "Fix its permissions or remove it from the task folder."
            )
            continue
        for finding in secrets.scan(body):
            problems.append(
                f"secret in {path.name} at {secrets.describe(finding)}. Remove it: report only "
                "whether the secret is configured (`api_key: configured`). Its value, length, "
                "hash and prefix all help to recover it and are refused too (§10)."
            )
    return problems


def run_state(ledger: Path) -> dict[str, Any]:
    """Derive the run state from the journal.

    There is no sidecar any more (invariant 34): the journal's last matching record is the
    state, so the gate, the state CLI and the drift check cannot disagree.

    Args:
        ledger: Ledger file.

    Returns:
        Mapping with ``phase``, ``status``, ``hypothesis`` and ``transitions``.

    Raises:
        SystemExit: When the journal is unreadable — the gate must not guess a phase.
    """
    try:
        return journal.state_of(ledger)
    except journal.JournalError as exc:
        _fail_closed(str(exc))
        raise  # unreachable; _fail_closed exits


def terminal_status_problems(text: str, status: str) -> list[str]:
    """Validate the fields a terminal status must carry with it.

    The status is written *together with* its evidence — a decision nobody can audit is
    not a decision (invariants 19, 28, 29). Each refusal names the missing field, because
    "do not edit code" tells the agent the run is over but not that it forgot something.

    Args:
        text: Full ledger contents.
        status: Status read from the ledger.

    Returns:
        Refusals, in the order the agent should fix them. Empty when the status is complete.
    """
    problems: list[str] = []

    if _REPORT_RE.search(text) is None:
        problems.append(
            f"`STATUS: {status}` without `## Report`. The status and the report are written "
            "by the same step: Summary, root cause, what changed, the results table, the "
            "remainder, what is needed from the operator, lessons."
        )

    if status == "PARTIAL":
        heading = _REMAINING_RE.search(text)
        if heading is None:
            problems.append(
                "`STATUS: PARTIAL` without `## Remaining`. A partial run hands over a list: "
                "what is left, why it is not done, how it is verified, and who closes it."
            )
        else:
            tail = text[heading.end() :]
            next_heading = re.search(r"^##[ \t]", tail, re.MULTILINE)
            section = tail[: next_heading.start()] if next_heading else tail
            # A table's header rule carries no content: count only real items, so a lone
            # `|---|---|` does not pass for a handover.
            items = [
                line
                for line in section.splitlines()
                if _REMAINING_ITEM_RE.match(line) and not _REMAINING_TABLE_RULE_RE.match(line)
            ]
            if not items:
                problems.append(
                    "`## Remaining` exists but lists nothing. An empty remainder means the work "
                    "is DONE; add at least one item — a bullet, a numbered entry, or a table row "
                    "stating what is left, why, how it is verified and who closes it."
                )

    if status == "BLOCKED":
        reason = _BLOCKED_REASON_RE.search(text)
        if reason is None:
            problems.append(
                "`STATUS: BLOCKED` without `Причина:`. Name one of: "
                + ", ".join(BLOCKED_REASONS)
                + "."
            )
        elif reason.group(1).strip().strip("`") not in BLOCKED_REASONS:
            problems.append(
                f"`Причина: {reason.group(1).strip()}` is not one of the listed reasons: "
                + ", ".join(BLOCKED_REASONS)
                + "."
            )
        if _LOGS_RE.search(text) is None:
            problems.append(
                "`STATUS: BLOCKED` without `Логи:`. Give the raw-data directory or the key "
                "lines, otherwise the operator has nothing to act on."
            )

    return problems


#: A reproduction was recorded: the ledger is a bug-fix run by its own step 1.
_RED_TEST_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}(?:FAILING TEST|RED TEST|RED):", re.MULTILINE
)

#: The full-suite baseline recorded before any change, step 1.4. The marker prefix is written out
#: rather than reused: `M` is declared further down the file, and a module-level pattern cannot
#: depend on a name defined after it.
_BASELINE_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}BASELINE:", re.MULTILINE
)


def is_tooling_ledger(text: str | LedgerTexts) -> bool:
    """Whether this ledger is a tooling task rather than a bug-fix run.

    The distinction decides what advice a refusal may give: a bug-fix run reaches phase 4 by writing
    a hypothesis, and a tooling task never can, because no `Attempt` and no `### H<n>` will ever be in
    it (F33). Measured over the two ledgers the gate was asked about on 2026-11-29: both have zero of
    both, and all four advised edges refuse.

    Also conservative in the other direction: a ledger that has recorded its reproduction — a
    `FAILING TEST:` or a `BASELINE:` line, steps 1.4 and 1.5 — is a bug-fix run **even before** it
    writes its first hypothesis. Without that, the phase-1 refusal stopped naming the transition to
    an agent that had done exactly what phase 1 asks, and a test caught it.

    **Read over the whole run.** A split task's `H0` lives in its subtask file; read from the main
    task alone it looked like a task that will never reach phase 4, and the refusal offered
    `Phase gate: off` — a reachable action, and the wrong one.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        ``True`` when the ledger has no attempt, no hypothesis, and no reproduction.
    """
    joined = _joined(text)
    if _RED_TEST_LINE_RE.search(joined) or _BASELINE_LINE_RE.search(joined):
        return False
    try:
        attempts = count_attempts(text)
    except CounterResetError:
        return False
    return attempts == 0 and count_hypotheses(text) == 0


def _closed_run_refusal(status: str, *, changelog: bool) -> str:
    """The refusal for a write into a `DONE`/`PARTIAL` run, branched by what the write is for.

    Two cases, because the right next step differs. An edit to **code** in a finished run belongs to
    a new task — the remainder is listed for whoever picks it up. A **`CHANGELOG.md`** entry is the
    record of *this* run, so a new ledger is the one place it must not go: it would file the record of
    a finished task under a task that did not do the work. Measured 2026-11-29 (ST-27 F2): the single
    text sent a finished run to a new ledger, twice, and the operator caught it.

    Both texts name a reachable action. The changelog one names the reopen, because since the status
    is read from the journal the reopen is what lifts the ban — before that, the advice pointed at a
    door the gate itself had locked.

    Args:
        status: The terminal status the run carries.
        changelog: Whether this write targets `CHANGELOG.md`.

    Returns:
        The refusal message.
    """
    if not changelog:
        return (
            f"This bug is already marked STATUS: {status}. A partial run is finished, not "
            "paused: the remainder is listed for the next task, so editing code here would "
            "finish a run nobody is tracking. Start a new ledger."
        )
    return (
        f"This run is closed with STATUS: {status}, and the `CHANGELOG.md` entry is the record of "
        "this run — a new ledger would file it under a task that did not do the work. Reopen it: "
        f"`{_cli_path()} state <ledger> status RUNNING`, put the ledger's own `STATUS:` line back to "
        "`RUNNING` so the file and the journal agree, write the entry (invariant 49 still applies: a "
        "green run and `tested: <n>%`), then close it again with `status "
        f"{status}`."
    )


def _phase_ban_refusal(phase: int, ledger_text: str | LedgerTexts) -> str:
    """The refusal for a code write outside phase 4, naming a path this ledger can take.

    Advice is part of the refusal, so it has to be reachable. For a **tooling** ledger — one with no
    `Attempt` and no `### H<n>` — no edge out of phase 1 can pass its guards, and the old text sent the
    agent after a transition it could never make (F33: 4 of 4 advised edges refused). That ledger's
    documented exit is a whole `Phase gate: off` line, and saying so costs one sentence.

    Args:
        phase: Phase the run is in.
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        The refusal message.
    """
    head = (
        f"Phase {phase} forbids production-code changes: only Phase 4 (probe) may edit code, "
        "and only as a probe of a named hypothesis. Phases 1-3 collect evidence; Phase 5 judges it."
    )
    if not is_tooling_ledger(ledger_text):
        return (
            f"{head} Run `{_cli_path()} state <ledger> advance 4 --edge FIRST_GUESS "
            '--evidence "H0 created"` (or HYPOTHESIS_READY) once the preconditions are written.'
        )
    return (
        f"{head} This ledger holds no `Attempt` and no `### H<n>`, so no transition can pass its "
        "guards: it is a tooling task, not a bug-fix run. For tooling the documented exit is one "
        "whole line `Phase gate: off` in the ledger, which lifts this rule and nothing else. If the "
        "edit really is a probe, write the hypothesis first — `### H0` with Rank, Proposed, Origin, "
        "Mechanism and Prediction — and the usual advance becomes reachable."
    )


def _phase_gate_activation_refusal(phase: int) -> str:
    """Explain why a bug-fix ledger must explicitly activate the phase gate."""
    return (
        f"Phase {phase} forbids production-code changes because this ledger contains bug-fix "
        "markers but no whole-line `Phase gate: on`. "
        "Add that marker before editing production code; ordinary tooling/configuration tasks "
        "may omit the marker."
    )


def _writes_the_ledger(ledger: Path, args: dict[str, Any]) -> bool:
    """Whether this call addresses the ledger itself, rather than some other file.

    The status line belongs to the run's own task file. A document that quotes `STATUS: DONE` while
    describing history is not the run's status — reading it as one is the defect that once blocked a
    finished task forever (invariant 17b), and it fired again on a `CHANGELOG.md` entry.

    Args:
        ledger: Active ledger.
        args: Tool arguments.

    Returns:
        ``True`` when the addressed path resolves to the ledger.
    """
    raw = _target_path(args)
    if not raw:
        return False
    candidate = Path(raw.strip().strip("\"'`")).expanduser()
    if not candidate.is_absolute():
        candidate = _project_of(ledger) / candidate
    return _normalized(candidate) == _normalized(ledger)


def _record_limit_reached_phase5(ledger: Path, *, why: str) -> None:
    """Append one journal record: ``STATUS: LIMIT_REACHED`` and ``to: 5`` (TASK-091 ST-6 C).

    Args:
        ledger: Active ledger.
        why: One-line reason for the transition.
    """
    phase_now = read_phase(ledger)
    journal.append_event(
        ledger,
        event="advance",
        why=why,
        **{
            "from": phase_now,
            "to": 5,
            "status": "LIMIT_REACHED",
            "edge": "LIMIT_REACHED",
        },
    )


def _ensure_limit_reached_phase5(ledger: Path) -> None:
    """Repair a torn LIMIT_REACHED write that never advanced to phase 5.

    Args:
        ledger: Active ledger whose status is already ``LIMIT_REACHED``.
    """
    if read_phase(ledger) >= 5:
        return
    _record_limit_reached_phase5(
        ledger,
        why="repair: STATUS LIMIT_REACHED without phase-5 advance; cap enters phase 5",
    )


def _commit_limit_reached_phase5_if_needed(
    ledger: Path, *, tool: str, args: dict[str, Any]
) -> None:
    """Append the LIMIT_REACHED→phase 5 journal record after an allowed call (TASK-092 ST-1).

    Args:
        ledger: Active ledger.
        tool: Lowercased tool name.
        args: Tool arguments of the allowed call.
    """
    text = ledger.read_text(encoding="utf-8", errors="replace")
    status = read_status(text)
    claimed = status
    if tool not in _SHELL_TOOLS and _writes_the_ledger(ledger, args):
        prospective = _prospective_body(text, tool, args, _target_path(args), ledger)
        if prospective is not None:
            claimed = read_status(prospective)
    if status == "LIMIT_REACHED":
        _ensure_limit_reached_phase5(ledger)
    elif _is_limit_reached_ledger_write(
        tool=tool, args=args, ledger=ledger, claimed=claimed
    ):
        _record_limit_reached_phase5(
            ledger,
            why="attempt cap: STATUS LIMIT_REACHED enters phase 5 where the report is written",
        )


def _is_limit_reached_ledger_write(
    *,
    tool: str,
    args: dict[str, Any],
    ledger: Path,
    claimed: str,
) -> bool:
    """Whether this call is the ledger write that sets ``STATUS: LIMIT_REACHED``.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.
        ledger: Active ledger.
        claimed: Status read from the prospective body (or current text).

    Returns:
        ``True`` when the write addresses the ledger and claims ``LIMIT_REACHED``.
    """
    if claimed != "LIMIT_REACHED":
        return False
    if tool in _SHELL_TOOLS:
        return False
    return _writes_the_ledger(ledger, args)


def _terminal_phase_refusal(phase: int, status: str) -> str:
    """The refusal for a finished status written before phase 5 (invariant 54).

    The status is the run's own statement that the automaton ran, so it is judged by the journal
    rather than by what the ledger says about itself. The advice names a transition this ledger can
    actually make: a run reading it has the markers of the phase it is in, and the next edge out of
    that phase is the one to call. Telling it "reach phase 5" without naming how is the
    unreachable-advice defect ST-25 measured in the phase ban.

    Args:
        phase: Phase the journal records.
        status: The terminal status being written.

    Returns:
        The refusal message.
    """
    next_step = {
        1: "advance 2 --edge REPRODUCED",
        2: "advance 4 --edge FIRST_GUESS (or 3 --edge ALREADY_TRIED)",
        3: "advance 4 --edge HYPOTHESIS_READY",
        4: "advance 5 --edge PROVEN",
    }.get(phase, "advance 2 --edge REPRODUCED")
    return (
        f"`STATUS: {status}` is written by phase 5, and the journal puts this run in phase {phase}: "
        "no transition reaching phase 5 is recorded, so the run has not been through the automaton "
        "it is declaring finished. The status is not a summary of the ledger's contents; it is the "
        f"claim that the phases ran. Next edge from phase {phase}: `{_cli_path()} state <ledger> "
        f"{next_step} --evidence \"<what justified the move>\"`. If the work really is unfinished "
        "and the operator is needed, `BLOCKED` is available from any phase and asks no "
        "preconditions (§9) — with `Причина:` and `Логи:`."
    )


def legacy_ledger(text: str) -> bool:
    """Whether this ledger was started under bug-fixer 2.x.

    Three signals together, and all three are needed:

    * a ``## Iteration N`` heading — 2.x wrote it as the pass marker;
    * at least one ``### F<n>`` block — so a fresh 3.0 ledger, which has the
      heading but no records yet, is not mistaken for a stale one;
    * **no** ``| Kind |`` field and no ``### H<n>`` — 3.0's records always carry a
      kind, and hypotheses are its whole structure.

    The spec's own rule (``## Iteration N`` and no ``### H<n>``) is not enough on
    its own: phase 1 of a legitimate 3.0 run writes exactly that heading before any
    hypothesis exists, so the naive version refuses every new run at its first step.

    Treating an old ledger as a fresh phase 1 would revive finished work under rules
    it never knew, and each refusal would look like a bug in the gate.

    Args:
        text: Full ledger contents.

    Returns:
        ``True`` when the ledger carries the 2.x signature.
    """
    if _LEGACY_ITERATION_RE.search(text) is None:
        return False
    if count_hypotheses(text) > 0:
        return False
    if not _LEGACY_FINDING_RE.search(text):
        return False
    return re.search(r"^\|\s*Kind\s*\|", text, re.MULTILINE) is None


def read_phase(ledger: Path) -> int:
    """Read the current phase from the journal's last ``advance`` record.

    Args:
        ledger: Ledger file.

    Returns:
        Phase number (1 to 5); ``PHASE 0`` is outside the automaton by design.
        A missing journal means the run has not started: phase 1, not a refusal
        (invariant 36).

    Raises:
        SystemExit: When the journal is unreadable or records an invalid phase — the
            gate must not guess.
    """
    return int(run_state(ledger)["phase"])


def _test_paths(ledger: Path) -> list[str]:
    """Read the project's test path prefixes from its contract.

    One place, one rule: ``bug-fixer.project.md`` in the project root, which is what the
    skill's Step 0 creates. The plugin used to also look for a filled ``repo-contract.md``
    under ``skills/<id>/references`` — the layout of the repository the plugin was written
    in. In any other project that path means nothing, and in a clone of the plugin there is
    no ``skills/`` above it at all.

    Parsing is shared with ``contract.test_paths`` / ``read_field`` so ``doctor`` and the
    gate cannot disagree on bullet-prefixed or parenthetical spellings (TASK-098 ST-1).

    Args:
        ledger: Ledger file, used to walk up toward the project root.

    Returns:
        Path prefixes considered tests. Empty when no contract states them.
    """
    for base in [ledger.parent, *ledger.parents]:
        contract = base / "bug-fixer.project.md"
        if not contract.is_file():
            continue
        text = contract.read_text(encoding="utf-8", errors="replace")
        return contract_module.test_paths(text)
    return []


# --- decision ----------------------------------------------------------------


def _is_path_finding(finding: secrets.Finding, line: str) -> bool:
    """Whether a `base64` finding is really a filesystem path.

    The `base64` rule is ``[A-Za-z0-9+/]{40,}={0,2}``. `/` is in its alphabet, so every path
    of 41 characters or more matches it — measured, and it masked ordinary targets until
    TASK-086 F25.

    A path is told from a token by two properties a base64 blob does not have in combination:
    it contains a `/`, and any `=` it carries is at the very end (base64 padding sits at the
    end too, but a path never has `=` in the middle of a segment).

    Only the `base64` rule is subject to this: a token prefix (`ghp_`, `sk-`, `AKIA`) or an
    assignment is a credential wherever it appears.

    The run is taken by offset from ``line``, not re-found inside ``excerpt``: the excerpt is
    the masked line, so a line holding two matches would answer for the wrong one.

    Args:
        finding: One scanner finding of ``line``.
        line: The line the finding came from.

    Returns:
        ``True`` when the finding is a path and may be recorded as-is.
    """
    if finding.rule != "base64":
        return False
    run = line[finding.start : finding.end]
    # A commit identifier is allowed only when the surrounding text identifies it as repository
    # metadata. A bare hex digest can still be derived secret material and must remain refused.
    if (
        all(character in "0123456789abcdefABCDEF" for character in run)
        and re.search(r"\b(?:commit|revert(?:ed)?|revision|sha(?:1|256)?)\b", line, re.IGNORECASE)
    ):
        return True
    if "/" not in run:
        return False
    # A path has no `=` except possibly inside a filename; base64 padding is only at the end.
    return "=" not in run.rstrip("=")




def _journal_target(tool: str, args: dict[str, Any]) -> str:
    """The goal of the call, as the journal should record it (§5.4).

    The path for a write tool, the command line for a shell tool — the same value
    ``_is_write_attempt`` already returns, re-derived here because a refusal can be decided
    before that classification runs (an unknown tool, for instance).

    The command line is recorded **whole** (TASK-086 ST-10). It used to be cut at 400
    characters with a ``truncated`` flag, and a cut field answers "what was attempted" as
    poorly as a missing one: the start of a heredoc is visible, the point of it is not. The
    one thing that is not part of the call is a heredoc *body* — data, not invocation — so the
    body becomes ``[body: N lines, M bytes]`` and every argument stays.

    A command line is the first place a credential reaches the journal, so the value passes
    the §10 scanner: on a finding the **matched span** becomes ``<redacted: rule>`` and the rest
    of the call is kept (TASK-086 ST-12). Before that, the whole field was replaced by the rule
    name, which protected the value and destroyed the answer: a four-argument command carrying a
    token was recorded as ``<redacted: assignment>`` alone. §10 forbids the value, not the
    command around it.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.

    Returns:
        The target as it should be journalled; empty when the payload names none.
    """
    if tool in _SHELL_TOOLS:
        raw = _shell_command(args)
    else:
        raw = _target_path(args)
    if not raw:
        return ""

    # Bodies are summarised first, so the scan sees what will actually be written: a credential
    # that lives only in a heredoc body never reaches the journal, because the body does not.
    recorded = _command_without_heredoc_bodies(raw) if tool in _SHELL_TOOLS else raw

    # A path is not a credential, and the `base64` rule cannot tell them apart: its pattern is
    # `[A-Za-z0-9+/]{40,}` and `/` is in that alphabet, so any path of 41+ characters matches
    # (measured: TASK-086 F25). Masking an ordinary path leaves the field saying nothing, which is
    # the opposite of its purpose.
    #
    # The exemption is therefore per MATCH, not per rule and not per target shape: a base64-looking
    # run is kept only when it is a path — it contains a `/` and every `=` it carries is at the
    # very end (base64 padding). A shell command keeps its exemption for paths *inside* it, while
    # a token pasted into the same command is still masked.
    return secrets.mask(recorded, keep=_is_path_finding)


def decide(
    *,
    ledger: Path | None,
    tool: str,
    args: dict[str, Any],
    dev_plugin: bool = False,
    mcp_servers: Sequence[str] = (),
) -> Verdict:
    """Decide whether a tool call is allowed, and record a refusal.

    A refusal is part of the run's history (§5.4 lists ``deny`` among the events), so the
    wrapper writes it down before returning. The record names the tool and carries the
    reason, which is exactly what the journal is for: answering "why was I blocked here"
    later without replaying the run.

    Args:
        ledger: Active ledger, or ``None`` when no bug-fixer run is under way.
        tool: Lowercased tool name.
        args: Tool arguments.
        dev_plugin: Allow edits to the plugin's own skill tree. Set only from the explicit
            `--dev-plugin` flag: a run that can rewrite its guard has no guard (invariant 47).
        mcp_servers: MCP server names the harness declared for this call. OpenCode names an MCP
            tool ``<server>_<tool>``, so without this statement the gate cannot tell it from an
            unknown tool (TASK-079.6).

    Returns:
        The verdict for this call.
    """
    verdict = _decide(
        ledger=ledger,
        tool=tool,
        args=args,
        dev_plugin=dev_plugin,
        mcp_servers=mcp_servers,
    )
    if ledger is not None and verdict.allow:
        # TASK-092 ST-1: commit LIMIT_REACHED→phase 5 only after allow. Recording inside
        # `_decide` before later `_deny` paths left the journal ahead of a refused write.
        _commit_limit_reached_phase5_if_needed(ledger, tool=tool, args=args)
    if ledger is not None and not verdict.allow:
        target = _journal_target(tool, args)
        fields: dict[str, Any] = {
            "tool": tool,
            # `phase` is read here rather than threaded through every `_deny` site: it is a
            # property of the run, not of the rule, and the ledger is the only input the
            # journal needs.
            "phase": _phase_or_none(ledger),
            "verdict_of": verdict.verdict_of,
            "ledger": str(ledger.resolve()),
        }
        # A tool the gate cannot classify names no target. Omitting the field says "not
        # recorded"; an empty string would read as "it tried nothing", a different fact.
        if target:
            fields["target"] = target
        try:
            journal.append_event(ledger, event="deny", why=verdict.reason, **fields)
        except OSError as error:
            # Keep the original denial, but expose that its audit record was lost.
            verdict = replace(verdict, diagnostic=str(error))
    return verdict


def _phase_or_none(ledger: Path) -> int | None:
    """The run's phase, or ``None`` when the journal cannot be read.

    A refusal is journalled before the phase is necessarily known — a missing ledger, a
    corrupt journal — and inventing "phase 1" would be the silent guess §0 forbids.

    Args:
        ledger: Ledger being enforced.

    Returns:
        Phase 1-5, or ``None``.
    """
    try:
        return int(journal.state_of(ledger)["phase"])
    except (journal.JournalError, OSError):
        return None


def _decide(
    *,
    ledger: Path | None,
    tool: str,
    args: dict[str, Any],
    dev_plugin: bool = False,
    mcp_servers: Sequence[str] = (),
) -> Verdict:
    """Decide whether a tool call is allowed.

    Args:
        ledger: Active ledger, or ``None`` when no bug-fixer run is under way.
        tool: Lowercased tool name.
        args: Tool arguments.
        dev_plugin: Allow edits to the plugin's own skill tree (invariant 47).
        mcp_servers: MCP server names the harness declared for this call (TASK-079.6).

    Returns:
        The verdict for this call.
    """
    if ledger is None:
        return _deny(
            "no project contract found, so there is nothing to enforce: the agent would not "
            "know which command runs the tests, where findings go, or what this project "
            "forbids. Run `bugfixer init` to write a starting contract, fill in its `<…>` "
            "placeholders, and confirm with `bugfixer doctor` (spec §6 phase 0). If this "
            "project does not use bug-fixer at all, remove the hook instead of leaving it "
            "here — a gate that cannot be configured protects nothing.",
            verdict_of="no-ledger",
        )

    text = ledger.read_text(encoding="utf-8", errors="replace")
    if legacy_ledger(text):
        return _deny(
            "this ledger was started under bug-fixer 2.1 (it has `## Iteration N` and no "
            "`### H<n>` hypotheses). Finish it under 2.1, or start a new ledger for this bug: "
            "its history has no hypotheses, so the 3.0 guards would refuse every transition "
            "and the refusals would look like a broken gate.",
            verdict_of="legacy-ledger",
        )
    # One read of the run for the whole decision. The split moved `### H<n>` and `### F<n>` into
    # `tasks/TASK-<n>/ST-<k>.md`, and a reader given only `text` would silently see none of them.
    run = ledger_texts(ledger)

    # Invariant 55, before every other rule including the read/write split: escalation is not a
    # question of what the command does. `sudo cat file` is a read by intent and root by effect, so
    # classifying it first would let it through as a read — measured 2026-11-29: the gate answered
    # allow to `sudo pytest tests/`, while §15 claimed it refused.
    if tool in _SHELL_TOOLS:
        escalated = _escalation_in(_shell_command(args) or "")
        if escalated:
            return _deny(_privilege_refusal(escalated), verdict_of="privilege-escalation")

    try:
        is_write, detail = _is_write_attempt(tool, args, mcp_servers=mcp_servers)
    except UnknownToolError as exc:
        # An active run plus a call the gate cannot classify is a wiring defect,
        # not a read. Deny so the operator sees it on the first call.
        return _deny(
            f"{exc}. The gate cannot prove this call is safe, so it is denied. "
            "Either the harness renamed a tool (fix the adapter) or the payload "
            "shape changed (fix the gate).",
            verdict_of="unknown-tool",
        )
    except UnreadableCommandError as exc:
        return _deny(
            f"{exc}. A shell call whose command cannot be read cannot be shown to be "
            "test-only, so it is denied during an active run.",
            verdict_of="unreadable-command",
        )

    # TASK-120: the grant verb is the operator's act of approval. An agent that could run it
    # could grant itself access, so it is refused before any write/read split or phase rule.
    if tool in _SHELL_TOOLS and re.search(
        r"\bbugfixer\s+allow-outside\b", _shell_command(args) or ""
    ):
        return _deny(
            "`bugfixer allow-outside` is the operator's approval, not an agent command. Ask the "
            "operator to run it in their terminal; the agent cannot write the journal or grant "
            "itself access (TASK-120).",
            verdict_of="operator-only",
        )

    if not is_write:
        # Invariant 51: an inline script is refused on its **form**, not on what it does. A
        # read-only `python3 -c` reaches this line because the gate classified it as a read —
        # and classifying it correctly would need a Python parser, which §5.5 explains is
        # deliberately out of scope. The refusal therefore says "write a file", not "you wrote".
        # Invariant 53: not in phase 4, where a one-off program is the probe itself. The phase is
        # read here rather than later because this branch returns before the phase rules.
        in_probe_phase = read_phase(ledger) == 4 and phase_gate_enabled(text)
        if tool in _SHELL_TOOLS and _is_inline_script(detail) and not in_probe_phase:
            return _deny(_inline_script_refusal(), verdict_of="inline-script")
        # TASK-091 ST-4: a whole-file Read of a large file is refused; use a range or
        # `bugfixer read`. Threshold measured from TASK-090 (largest useful ranged opens
        # were hundreds of lines; 400 is the first adopted N — not a token ceiling).
        # Tooling ledgers (`Phase gate: off`) skip this: they edit the plugin itself.
        if phase_gate_enabled(text):
            whole_file = _whole_file_read_problem(tool, args, ledger)
            if whole_file is not None:
                return _deny(whole_file, verdict_of="whole-file-read")
        return Verdict(allow=True)

    # TASK-092 ST-3: once mirrored, the user task file is read-only except via
    # `bugfixer mirror --brief-report` (CLI). Agent Write/StrReplace into that file is refused.
    mirrored_user = _mirrored_user_file_write_problem(tool, args, ledger)
    if mirrored_user is not None:
        return _deny(mirrored_user, verdict_of="mirrored-user-file")

    # Invariant 33: the journal is history, and history is written by the runtime. This
    # check comes before every phase rule so the refusal names the real objection; told
    # "phase 1 forbids this", the agent would wait for phase 4 and try again.
    if _is_journal_write(detail, ledger, tool):
        return _deny(
            f"the run journal {journal.journal_path(ledger).name} is written by the gate, not "
            "by the agent (spec §5.4, invariant 33). Every state change goes through the state "
            f"CLI, which appends one record: `{_cli_path()} state <ledger> advance <phase> "
            "--evidence <why>`. Findings belong in the task file, not in the journal.",
            verdict_of="journal-write",
        )

    status = effective_status(ledger, text)
    if status == "UNREADABLE":
        return _deny(
            "the ledger's `STATUS:` line is not one of RUNNING, DONE, PARTIAL, "
            "LIMIT_REACHED, BLOCKED. An unreadable status is not read as RUNNING.",
            verdict_of="unreadable-status",
        )
    mirror_maintenance = status == "PARTIAL" and _is_existing_mirror_maintenance_target(
        args, ledger
    )

    # Invariant 54: a finished status is written by a phase that ran. The claim usually *arrives*
    # in the write under judgement, not on disk — reading only the file let a ledger go from
    # blank to `STATUS: DONE` with an empty journal in one call (measured 2026-11-29). So the
    # prospective body is judged when the call addresses the ledger itself.
    #
    # Only the ledger: the status belongs to the run, and this rule refuses *writes*, so it must
    # not read a status line out of whatever file is being edited. Judging every target refused a
    # `CHANGELOG.md` entry that merely quoted `STATUS: DONE` from its own history — the gate
    # treating a document as the run, which is the defect that once blocked a finished task
    # forever (invariant 17b).
    claimed = status
    if tool not in _SHELL_TOOLS and _writes_the_ledger(ledger, args):
        prospective = _prospective_body(text, tool, args, _target_path(args), ledger)
        if prospective is not None:
            claimed = read_status(prospective)
    if claimed in {"DONE", "PARTIAL"}:
        phase_now = read_phase(ledger)
        if phase_now < 5:
            return _deny(
                _terminal_phase_refusal(phase_now, claimed),
                verdict_of="terminal-phase",
            )

    # TASK-091 ST-6 option C / TASK-092 ST-1: journal commit of LIMIT_REACHED→phase 5 happens
    # in ``decide()`` *after* allow — not here — so a later ``_deny`` cannot leave the journal
    # ahead of the disk. Field checks below still see disk phase; a torn LIMIT_REACHED with
    # phase < 5 still requires ``## Report`` before allow (then commit repairs phase 5).

    # Invariants 19/28/29: a terminal status is written together with its evidence. The
    # field check runs *before* the status block so the refusal can name what is missing —
    # an agent told only "the run is over" cannot tell a forgotten field from a broken gate.
    #
    # LIMIT_REACHED is excluded while phase 5 is open for the report write: the status arrives
    # first (the transition), the report second. Judging the disk text for ``## Report`` before
    # that second write is exactly CR-33d. DONE/PARTIAL/BLOCKED still require their fields.
    # A first transition (disk still RUNNING, claimed LIMIT_REACHED) skips this block so the
    # report can follow in phase 5; a torn disk LIMIT_REACHED with phase < 5 still needs fields.
    if (status in {"DONE", "PARTIAL", "BLOCKED"} and not mirror_maintenance) or (
        status == "LIMIT_REACHED" and read_phase(ledger) < 5
    ):
        lingering = secret_problems(ledger, text)
        if lingering:
            return _deny(
                "the task still holds a secret, so the run cannot be declared finished: "
                + lingering[0]
                + " Remove it first — the status would record a finished run beside an "
                "unresolved leak (§10, invariant 26).",
                verdict_of="secret-in-record",
            )
        judged = text
        if (
            status == "LIMIT_REACHED"
            and tool not in _SHELL_TOOLS
            and _writes_the_ledger(ledger, args)
        ):
            prospective = _prospective_body(text, tool, args, _target_path(args), ledger)
            if prospective is not None:
                judged = prospective
        field_problems = terminal_status_problems(judged, status)
        if field_problems:
            return _deny(
                field_problems[0] + " The run is over either way, so this is written down "
                "rather than fixed by editing code.",
                verdict_of="terminal-field",
            )

    if status in {"DONE", "PARTIAL"} and not mirror_maintenance:
        return _deny(
            _closed_run_refusal(
                status, changelog=_is_changelog_write(detail, tool, ledger)
            ),
            verdict_of="terminal-status",
        )
    if status == "BLOCKED":
        return _deny(
            "This bug is marked STATUS: BLOCKED. Do not edit code. Ask the user for the "
            "artefacts you listed and start a new run when they arrive.",
            verdict_of="terminal-status",
        )
    if status == "LIMIT_REACHED" and _is_code_write(
        detail, ledger, tool, dev_plugin=dev_plugin
    ):
        return _deny(
            "This run reached the attempt limit. Write the phase-5 report or start a new run; "
            "production-code changes are not allowed.",
            verdict_of="terminal-status",
        )

    # Invariant 3: at ``A = 10`` the only correct next action is ``LIMIT_REACHED``. This is
    # checked before the phase-4 marker rules, because a refused cap is not an instruction
    # about markers — telling the agent to add `Working on:` when the run is over is the
    # wrong next step. The status write itself is the transition (ST-6 C) and is not refused.
    try:
        attempts = count_attempts(run)
    except CounterResetError as exc:
        return _deny(str(exc), verdict_of="counter-reset")
    if attempts >= MAX_ATTEMPTS and read_phase(ledger) < 5:
        if _is_limit_reached_ledger_write(
            tool=tool, args=args, ledger=ledger, claimed=claimed
        ):
            # Transition already recorded above when claimed was LIMIT_REACHED.
            pass
        else:
            return _deny(
                f"Attempt cap reached ({attempts} of {MAX_ATTEMPTS}). Write "
                "`STATUS: LIMIT_REACHED` — that write enters phase 5, where `## Report` is "
                "written (spec §4.10 / §9; TASK-091 ST-6).",
                verdict_of="attempt-cap",
            )

    phase = read_phase(ledger)
    allowed, allowlist_problem = _approved_paths(ledger, text, _project_of(ledger))
    if allowlist_problem:
        return _deny(allowlist_problem, verdict_of="outside-project")
    # Invariant 43 before every phase rule: the boundary is not a phase question. Told "phase 1
    # forbids this", an agent would wait for phase 4 and try the same out-of-project write again.
    outside = _outside_project_targets(detail, ledger, tool, allowed=allowed)
    if outside:
        return _deny(
            "this writes outside the project ("
            + ", ".join(outside)
            + "). The plugin works inside the open project and its subdirectories only: no "
            "writes to /tmp or any other system directory, in any phase. Keep temporary files "
            "inside the project — the `Raw dumps:` directory of the contract, or the task file "
            "itself. If a system file really has to change, print the command and let the user "
            "run it (spec §15, invariant 43). An approved path needs `bugfixer allow-outside "
            "<task> add <paths>` run by the operator in a terminal; the agent cannot grant "
            "itself access.",
            verdict_of="outside-project",
        )
    # Invariant 53: phase 4 traces only the secret prohibition and the project boundary. The phase
    # exists to edit code, repeatedly, in a queue of hypotheses; a rule that costs a turn there costs
    # it on the one action the phase is for. Measured before this rule (2026-11-29): 0 of 101 recorded
    # refusals happened in phase 4 — the change buys the next probe run, not the past.
    #
    # The two that stay are the ones an irreversible leak makes different: a secret written into a
    # record cannot be taken back, and a file outside the project is not the task's to change. The
    # boundary check has already run above, before this point; the secret scan runs below, after it.
    probe_phase = phase == 4 and phase_gate_enabled(text)

    # Invariant 51 for the writing form: a heredoc into an interpreter is classified as a write,
    # so it reaches here rather than the "not a write" branch above. Placed after the journal and
    # project-boundary rules (each names a more specific objection) and before the changelog and
    # phase rules: the ban is about the form, so "wait for phase 4" would be the wrong advice —
    # the same command is refused in phase 4 too. Since invariant 53 it is refused everywhere
    # **except** phase 4, where a one-off program is the probe itself.
    if tool in _SHELL_TOOLS and _is_inline_script(detail) and not probe_phase:
        return _deny(_inline_script_refusal(), verdict_of="inline-script")
    # Invariant 49: `CHANGELOG.md` is a claim that a change is finished, so it is judged by
    # evidence rather than by phase. Placed before the phase rules because "wait for phase 4"
    # would be the wrong advice — the entry is written *after* a probe proved itself, in any phase.
    # In phase 4 there is no verdict yet to back the claim, so the judgement belongs to phase 5
    # (invariant 53): the file is written, and the check still applies when the run ends.
    if _is_changelog_write(detail, tool, ledger) and not probe_phase:
        problem = _changelog_problem(args, ledger)
        if problem:
            return _deny(problem, verdict_of="changelog-evidence")
        # The claim is backed by evidence, so the phase ban does not apply to this file.
        return Verdict(allow=True)

    code_write = _is_code_write(detail, ledger, tool, dev_plugin=dev_plugin)
    if _is_plugin_tree_write(detail, ledger, tool) and not dev_plugin:
        return _deny(
            "writes to the plugin tree require the explicit `--dev-plugin` flag; "
            "a run that can rewrite its own guard has no guard.",
            verdict_of="plugin-write",
        )
    if (
        code_write
        and phase != 4
        and not phase_gate_enabled(text)
        and _PHASE_GATE_OFF_RE.search(_joined(text)) is None
        and not is_tooling_ledger(text)
    ):
        return _deny(_phase_gate_activation_refusal(phase), verdict_of="phase-ban")

    if phase != 4 and phase_gate_enabled(text) and code_write:
        return _deny(_phase_ban_refusal(phase, run), verdict_of="phase-ban")

    # Invariant 27 (the edit is attributable to a named hypothesis) and §4 (markers are whole lines)
    # are still requirements of the record — the skill asks for both — but since invariant 53 they no
    # longer refuse a probe. The ledger carries the record either way, and a bookkeeping error is
    # reported in the phase-5 report rather than paid for with a refused edit.

    if table_form_attempt(run) and not probe_phase:
        return _deny(
            "The ledger writes `Attempt`/`Recheck` as a table row. Markers are whole lines: "
            "write `Attempt 3 consumed` and `Recheck H1 #2` on their own line. The gate reads "
            "line starts, so a table cell is invisible and the transition never opens.",
            verdict_of="table-form",
        )

    # Only the cap is checked here: numbering is validated on `advance`, because a
    # hook runs on every tool call and parsing the whole ledger each time would
    # slow each write for a rule that only matters when the phase changes.

    refusals, notes = _secret_findings_for_write(ledger, text, tool, args)
    if refusals:
        return _deny(refusals[0], verdict_of="secret-in-record")
    if notes:
        # A secret exists elsewhere but this write does not add one: invite, do not block. The
        # operator's ruling is that invariant 26 forbids writing a secret, not working near one.
        return _allow(
            "a secret already exists in the task and is not being written now: "
            + notes[0]
            + " It is reported, not refused (§10: writing is refused, access is not)."
        )

    drift = task_drift(ledger, run)
    if drift:
        return _allow(drift)

    return Verdict(allow=True)


#: Fields that carry the **whole** new file body. A fragment (`new_string`) is not here: a fragment
#: scanned alone misses a secret it introduces into surrounding text, which was measured as a real
#: bypass (`probes/f19_bypass_check.py`).
_NEW_TEXT_FIELDS: Final[tuple[str, ...]] = ("content", "contents", "newText", "file_text")


def _prospective_body(
    current: str, tool: str, args: dict[str, Any], target: Path, ledger: Path
) -> str | None:
    """The text the addressed file will contain after this call, or ``None`` when unknown.

    Invariant 26 judges a record for secrets. Judging the **current** file made a fix impossible:
    an edit that removes the offending line was refused because the scan read the line it was
    about to delete (TASK-086 F19, mechanism measured in `probes/ha_scan_reads_disk.py`).

    So the content about to be written is what gets scanned. When the payload does not carry it —
    an edit shape the gate cannot reconstruct — the caller falls back to the file on disk, which is
    stricter, not looser.

    Args:
        current: The addressed file's present contents.
        tool: Lowercased tool name.
        args: Tool arguments.
        target: File the call addresses.
        ledger: Active ledger, for resolving relative targets.

    Returns:
        The prospective contents, or ``None`` when they cannot be reconstructed.
    """
    if tool in _SHELL_TOOLS:
        # A shell write goes through redirection or a heredoc; the gate does not reconstruct the
        # result, and guessing it would be the silent answer §0 forbids.
        return None

    for field in _NEW_TEXT_FIELDS:
        value = args.get(field)
        if isinstance(value, str):
            return value

    # An edit carries a fragment, not a file. Scanning the fragment alone would miss a secret that
    # the edit *introduces* into context the fragment does not contain (measured: a `new_string`
    # with a secret was allowed because nothing applied it to the body). Apply it, or fall back.
    old = args.get("old_string") or args.get("oldStr")
    new = args.get("new_string") or args.get("newStr")
    if isinstance(old, str) and isinstance(new, str):
        if old in current:
            return current.replace(old, new, 1)
        return None
    return None


def _secret_findings_for_write(
    ledger: Path, text: str, tool: str, args: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Secrets the write would produce, and secrets that already sit elsewhere (§10, invariant 26).

    Invariant 26 forbids *writing* a secret. It does not forbid working while a secret exists
    somewhere else — operator's ruling 2026-11-28 15:02: "the goal is to forbid writing secrets,
    not to forbid access to files that hold them". The previous version scanned every sub-task file
    on every write, so one stale record blocked the whole run, including edits to unrelated files
    (`probes/secret_presence_vs_write.py`, measured).

    The two questions are therefore separated and answered differently:

    * the body **this call will write** → refusal, because that is the write of a secret;
    * something already on disk **elsewhere** → a note, so the finding is not silently dropped while
      the run keeps working.

    Args:
        ledger: Ledger file.
        text: Ledger contents as they are on disk.
        tool: Lowercased tool name.
        args: Tool arguments.

    Returns:
        ``(refusals, notes)``. ``refusals`` is empty when the write introduces nothing.
    """
    target = _target_path(args)
    addressed: Path | None = None
    if target:
        candidate = Path(target).expanduser()
        addressed = candidate if candidate.is_absolute() else _project_of(ledger) / candidate
        addressed = _normalized(addressed)

    def describe(where: str, finding: secrets.Finding) -> str:
        """One finding as a sentence naming the place and the rule.

        Args:
            where: File name the finding sits in.
            finding: The scanner finding.

        Returns:
            The sentence.
        """
        return (
            f"secret in {where} at {secrets.describe(finding)}. Values, lengths, hashes and "
            "prefixes all help to recover it and are refused too (§10)."
        )

    refusals: list[str] = []
    notes: list[str] = []
    replaced = False
    bodies: list[tuple[Path, str]] = [(_normalized(ledger), text)]
    for path in subtask_files(ledger):
        bodies.append(
            (
                _normalized(path),
                path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "",
            )
        )

    for key, body in bodies:
        is_target = addressed is not None and key == addressed
        if is_target:
            prospective = _prospective_body(body, tool, args, key, ledger)
            if prospective is not None:
                body = prospective
                replaced = True
        for finding in secrets.scan(body):
            if is_target:
                refusals.append(describe(key.name, finding))
            else:
                notes.append(describe(key.name, finding))

    # A file that does not exist yet is not in `subtask_files` — it lists what is on disk. So
    # creating one was never scanned: measured, `Write` of a record with a secret to a new
    # `TASK-<n>/ST-1.md` was allowed while the same write to an existing file was refused.
    #
    # The scan is bounded to the run's own records, and that bound is a fix, not a courtesy
    # (TASK-086 ST-12, measured). A norm has to quote the forms it forbids — the spec's own §10
    # table carries `api_key: len=51` — so scanning any addressed file made the document that
    # defines a rule uneditable by the rule: every `StrReplace` on the spec was refused with
    # `secret in bug-fixer-v3-spec.md at line 1007`, whatever it changed. Invariant 26 is about
    # records (`### F<n>`, findings, log output), and those live in the ledger and its sub-files.
    known = {key for key, _ in bodies}
    if addressed is not None and not replaced and addressed not in known:
        if _is_record_file(addressed, ledger):
            prospective = _prospective_body("", tool, args, addressed, ledger)
            if prospective is not None:
                for finding in secrets.scan(prospective):
                    refusals.append(describe(addressed.name, finding))

    # A secret written **through a shell command** was scanned by nothing: the branches above read the
    # body of a write payload and the files on disk, and a `printf … >> ledger` is neither (TASK-090 CR-21).
    # Only the command **text** is scanned, and only when the command addresses one of the run's own
    # records. Scanning every command would refuse reading a file that holds a credential, which the
    # operator explicitly allowed (2026-11-28 15:02: "the goal is to forbid writing secrets, not to forbid
    # access to files that hold them").
    if tool in _SHELL_TOOLS and not refusals:
        command = _shell_command(args) or ""
        for destination in _shell_write_destinations(command):
            resolved = Path(destination.strip().strip("\"'`")).expanduser()
            if not resolved.is_absolute():
                resolved = _project_of(ledger) / resolved
            if not _is_record_file(resolved, ledger) and _normalized(resolved) != _normalized(ledger):
                continue
            for finding in secrets.scan(command):
                refusals.append(describe(resolved.name, finding))
            break

    return refusals, notes


def _is_record_file(path: Path, ledger: Path) -> bool:
    """Whether a new file would be one of the run's own records (invariant 26).

    The secret rule judges records — the ledger, its sub-task files, findings, log output — not
    every document in the project. Measured reason for the bound: a norm quotes the forms it
    forbids, so a scan of any addressed file refused every edit to the spec, including the edit
    that fixes the norm (`probes/st12_norm_shapes.py`, TASK-086 ST-12).

    A path qualifies when it lives under the ledger's sub-task directory, or is a markdown file
    beside it — where §5.3a puts findings and notes. The ledger itself needs no branch here: it is
    always among the scanned bodies, so a call that addresses it never reaches this function.

    Args:
        path: File the call addresses.
        ledger: Ledger being enforced.

    Returns:
        ``True`` when the file would hold a record.
    """
    resolved = _normalized(path)
    folder = _normalized(subtask_directory(ledger))
    if resolved == folder or folder in resolved.parents:
        return True
    return resolved.parent == _normalized(ledger).parent and resolved.suffix == ".md"


def phase_gate_enabled(ledger_text: str) -> bool:
    """Whether the Phase-1 write ban applies to this ledger.

    Only an anchored ``Phase gate: on`` line activates the ban. Missing and legacy
    ``off`` markers leave ordinary/tooling tasks writable.

    Args:
        ledger_text: Full ledger contents.

    Returns:
        ``True`` only when the ledger explicitly opts in.
    """
    return _PHASE_GATE_ON_RE.search(ledger_text) is not None


def _addresses_ledger(detail: str, ledger: Path) -> bool:
    """Whether a write target names the ledger itself.

    Invariant 31 makes the task file writable in every phase: §5.3 puts ``### H<n>`` and
    ``### F<n>`` there, and a gate that refuses them forbids the work. The check is by
    resolved path, not by name — two ``TASK-999.md`` files in different directories are
    different files, and matching on the name alone would open the ban on the wrong one.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.

    Returns:
        ``True`` when every write target the call names is the ledger.
    """
    raw = Path(detail).expanduser()
    target = ledger.resolve()
    if raw.is_absolute():
        return raw.resolve() == target
    # A relative path can be relative to the harness's cwd, the ledger's directory or
    # any directory above it (``tasks/TASK-999.md`` from the project root). Every one
    # of those bases names the same file when it resolves to it.
    for base in (Path.cwd(), ledger.parent, *ledger.parents):
        if (base / raw).resolve() == target:
            return True
    return False


def _shell_write_targets(command: str) -> list[str]:
    """Destinations a shell command writes to.

    String search over the whole command cannot tell a write target from an argument,
    and removing the ledger's spelling leaves a dangling ``>>`` that still looks like a
    redirection. The targets are therefore read out: redirections, plus the arguments of
    the commands in ``_WRITE_COMMAND_RE`` that take a path.

    Args:
        command: Shell command line.

    Returns:
        Candidate destination paths, in command order; empty when none is named.
    """
    skeleton = _syntax_only(command)
    targets = [match.group(1) for match in _REDIRECT_TARGET_RE.finditer(skeleton)]
    for match in _WRITE_TARGET_COMMANDS_RE.finditer(skeleton):
        # A write verb is syntax, so it is found in the unquoted skeleton; its ARGUMENTS must
        # be sliced from the original, or a quoted path loses its quoting. `shlex` is used
        # rather than `str.split`, because a path may contain a space: `rm -f "my file.py"`
        # is one argument, and splitting it produced two phantom targets.
        segment = command[match.start(1) : match.end(1)]
        try:
            tokens = shlex.split(segment)
        except ValueError:
            # An unbalanced quote cannot be tokenised; falling back to splitting is what the
            # code did before, and it is still better than losing the target entirely.
            tokens = segment.split()
        # The verb decides which arguments are destinations. `sed -i 's/a/b/' tests/t.py` names one
        # destination and one pattern; collecting the pattern made the line a code edit wherever
        # the file was, which refused a phase-1 test edit — the edit phase 1 exists for (TASK-086).
        # The verb is the token before the captured arguments. `group(0)` begins with the separator
        # (`& cp …`), so splitting it gave an empty verb and every `cp` source was treated as a
        # destination — measured on `mkdir -p logs && cp a logs/b.before`. The verb is read from
        # the skeleton up to the arguments, skipping the flags that follow it (`sed -i`, `ln -s`).
        verb_match = re.search(
            r"(?:rsync|tar|unzip|cpio|scp|install|mv|cp|rm|tee|touch|mkdir|rmdir|truncate|dd"
            r"|chmod|chown|ln|sed|perl|git)(?:\s+-{1,2}[\w.-]+)*$",
            skeleton[: match.start(1)].rstrip(),
        )
        verb = verb_match.group(0).split()[0] if verb_match else ""
        in_place = verb in {"sed", "perl"}
        # `chmod`/`chown` take a mode or owner first; `dd` writes only its `of=` operand.
        skip_first = verb in {"chmod", "chown"}
        only_of = verb == "dd"
        script_taken = False
        positional = [
            (index, token)
            for index, token in enumerate(tokens)
            if not token.startswith("-") and token.strip() != ""
        ]
        for order, (_, token) in enumerate(positional):
            if in_place:
                if not script_taken:
                    # The first positional argument of `sed -i` / `perl -i` is the script, not a
                    # path. macOS spells "no backup" as an empty argument, which is dropped above
                    # rather than eating this slot — measured on the one recorded command that used
                    # the form, where the pattern took the script's place and the edit was refused.
                    script_taken = True
                    continue
            if skip_first and order == 0:
                continue
            if only_of and not token.startswith("of="):
                continue
            targets.append(token[3:] if token.startswith("of=") else token)
    return targets


def _shell_write_destinations(command: str) -> list[str]:
    """Destinations of a shell command, with copy sources removed.

    A copy names a source that is *read* and a destination that is *written*: `cp src/a.py
    logs/x.before` writes one file and reads another. The dump rule and the prose rule ask "is this
    write allowed", so they must see only the destination — otherwise the source disqualifies a
    destination that is open in every phase (TASK-086: the agent's backup into `logs/` was refused
    because the file it copied from was code).

    The phase rule keeps the full list: `mv src/a.py probes/x.py` writes only `probes/x.py`, and a
    new file under `probes/` is allowed in every phase (§5.6), so judging destinations alone there
    would let production code be moved past the phase ban by renaming it. That bypass was measured
    before this helper existed.

    Args:
        command: Shell command line.

    Returns:
        Candidate destinations, in command order; the full target list when no copy verb is present.
    """
    skeleton = _syntax_only(command)
    destinations: list[str] = [
        match.group(1) for match in _REDIRECT_TARGET_RE.finditer(skeleton)
    ]
    for match in _WRITE_TARGET_COMMANDS_RE.finditer(skeleton):
        segment = command[match.start(1) : match.end(1)]
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        verb_match = re.search(
            r"(?:rsync|tar|unzip|cpio|scp|install|mv|cp|rm|tee|touch|mkdir|rmdir|truncate|dd"
            r"|chmod|chown|ln|sed|perl|git)(?:\s+-{1,2}[\w.-]+)*$",
            skeleton[: match.start(1)].rstrip(),
        )
        verb = verb_match.group(0).split()[0] if verb_match else ""
        in_place = verb in {"sed", "perl"}
        positional = [token for token in tokens if not token.startswith("-") and token.strip()]
        if in_place and positional:
            positional = positional[1:]
        if verb in {"cp", "install", "ln", "rsync", "scp"} and positional:
            # A copy leaves the source intact, so only the last positional argument is written:
            # `cp a b c dir/` writes `dir/`.
            positional = positional[-1:]
        elif verb == "mv" and len(positional) > 1:
            # A move **removes** the source. Keeping only the destination would let
            # `mv src/a.py notes.txt` pass as a documentation write — the code disappears and the
            # rule sees a `.txt`. Measured: the same shape as the retirement of a draft file, which
            # is legitimate only because a moved file keeps its content in a place the phase rule
            # can still see.
            destinations.extend(positional[:-1])
            positional = positional[-1:]
        for token in positional:
            destinations.append(token[3:] if token.startswith("of=") else token)
    return destinations


def _addresses_ledger(detail: str, ledger: Path) -> bool:
    """Whether a write target names the ledger itself.

    Invariant 31 makes the task file writable in every phase: §5.3 puts ``### H<n>`` and
    ``### F<n>`` there, and a gate that refuses them forbids the work the skill exists to
    do. The check is by resolved path, not by name — two ``TASK-999.md`` files in
    different directories are different files, and a name match would open the ban on the
    wrong one.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.

    Returns:
        ``True`` when the target is the ledger.
    """
    return _names_path(detail, ledger)


def _names_path(detail: str, target: Path) -> bool:
    """Whether a path or shell target names ``target``, resolved.

    Args:
        detail: Path or shell token.
        target: File the caller is asking about.

    Returns:
        ``True`` when both name the same file.
    """
    raw = Path(detail).expanduser()
    resolved = target.resolve()
    if raw.is_absolute():
        return raw.resolve() == resolved
    # A relative path can be relative to the harness's cwd, the target's directory or a
    # directory above it (``tasks/TASK-999.md`` from the project root). Every one of those
    # bases names the same file when it resolves to it.
    for base in (Path.cwd(), target.parent, *target.parents):
        if (base / raw).resolve() == resolved:
            return True
    return False


def _is_journal_write(detail: str, ledger: Path, tool: str) -> bool:
    """Whether a call writes, truncates or removes the run journal.

    Invariant 33: the journal belongs to the runtime. A shell command is judged on its
    targets, so ``cat TASK-999.md.bugfixer.jsonl`` — a read — stays allowed while
    ``rm`` or ``>>`` on the same file does not.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.
        tool: Lowercased tool name.

    Returns:
        ``True`` when the call targets the journal.
    """
    journal_path = journal.journal_path(ledger)
    if tool in _SHELL_TOOLS:
        return any(_names_path(target, journal_path) for target in _shell_write_targets(detail))
    return _names_path(detail, journal_path)


def _require_test_paths(ledger: Path, tool: str) -> list[str]:
    """Read the contract's test paths, failing closed when it names none.

    Args:
        ledger: Ledger being enforced.
        tool: Lowercased tool name for the diagnostic.

    Returns:
        Path prefixes considered tests.
    """
    tests = _test_paths(ledger)
    if not tests:
        _fail_closed(
            "no 'Test paths:' entry in bug-fixer.project.md, so this "
            f"{tool} call cannot be shown to be a test edit"
        )
    return tests


#: File extensions that hold prose and data, never behaviour (invariant 46). These are writable in
#: every phase. Enumerating the *text* formats is shorter and safer than enumerating every source
#: language: a language nobody listed would be silently writable, while a text format nobody listed
#: is merely refused.
_DOC_SUFFIXES: Final[tuple[str, ...]] = (
    ".md",
    ".markdown",
    ".txt",
    ".rst",
    ".adoc",
    ".asciidoc",
    ".org",
    ".log",
    ".csv",
    ".tsv",
)

#: The directory a copy kept before an edit lives in (operator's decision, 2026-11-29 01:59). Named
#: separately from `logs/` because a backup is not output: mixing them makes both harder to find, and
#: the name is what a reader looks for.
_BACKUP_DIRECTORY: Final[str] = "backups"

#: The one text file whose write is a *claim* about the change rather than prose about it, and is
#: therefore gated by evidence instead of by path (invariant 49, §11a).
CHANGELOG_NAME: Final[str] = "CHANGELOG.md"

#: Files the installer and `init` write. Without them the plugin does not install at all, so they
#: are exempt in every phase, not only while a contract is missing (invariant 48).
PLUGIN_FILES: Final[frozenset[str]] = frozenset(
    {
        "bug-fixer.project.md",
        "AGENTS.md",
        "CLAUDE.md",
        ".gitignore",
    }
)

#: Path fragments of the harness wiring: the rules file the plugin owns and the hook config it
#: merges into. These are installation, so they are exempt alongside `PLUGIN_FILES`.
_PLUGIN_WIRING_MARKERS: Final[tuple[tuple[str, ...], ...]] = (
    (".cursor", "rules"),
    (".cursor", "hooks.json"),
    (".claude", "settings.json"),
    (".codex", "hooks.json"),
)

#: The skill tree itself. Invariant 47: during a run this is code — the same as the project's own —
#: and editing it needs `bugfixer --dev-plugin`, because a run that can rewrite its own guard has
#: no guard.
_SKILL_TREE_MARKERS: Final[tuple[tuple[str, ...], ...]] = (("skills", "bug-fixer"),)


def _matches_suffix(path: str, suffixes: tuple[str, ...]) -> bool:
    """Whether a path ends with one of these suffixes.

    Args:
        path: Path as written.
        suffixes: Lowercase suffixes including the dot.

    Returns:
        ``True`` when the suffix matches.
    """
    return path.lower().endswith(suffixes)


def _matches_markers(parts: tuple[str, ...], markers: tuple[tuple[str, ...], ...]) -> bool:
    """Whether a path's parts contain one of these ordered marker sequences.

    Args:
        parts: Path components.
        markers: Sequences that must appear consecutively.

    Returns:
        ``True`` on a match.
    """
    for marker in markers:
        width = len(marker)
        for index in range(len(parts) - width + 1):
            if parts[index : index + width] == marker:
                return True
    return False


def _is_plugin_file(path: str, root: Path, *, dev_plugin: bool = False) -> bool:
    """Whether a path is a file the plugin itself writes.

    Args:
        path: Path as written, absolute or relative to the project.
        root: Project directory.
        dev_plugin: When true, the skill tree counts as a plugin file too — the documented way to
            develop the plugin with its own gate installed (invariant 47).

    Returns:
        ``True`` for the contract, the rule files, the harness configs, and — only with
        ``dev_plugin`` — the skill tree.
    """
    candidate = Path(path.strip().strip("\"'`")).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    # Resolved **before** the marker test: `.cursor/rules/../../src/main.py` matches the wiring marker
    # on its raw components while landing in production code (TASK-090 CR-15).
    candidate = _normalized(candidate)
    if candidate.name in PLUGIN_FILES:
        return True
    parts = candidate.parts
    if _matches_markers(parts, _PLUGIN_WIRING_MARKERS):
        return True
    return dev_plugin and _matches_markers(parts, _SKILL_TREE_MARKERS)


def _is_skill_tree_path(path: str, root: Path) -> bool:
    """Whether a path resolves into the plugin's own skill tree."""
    candidate = Path(path.strip().strip("\"'`")).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return _matches_markers(_normalized(candidate).parts, _SKILL_TREE_MARKERS)


def _is_plugin_tree_write(detail: str, ledger: Path, tool: str) -> bool:
    """Whether a write targets the plugin tree and needs ``--dev-plugin``."""
    root = _project_of(ledger)
    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    return any(_is_skill_tree_path(target, root) for target in targets)


def _docs_paths(ledger: Path | None) -> list[str]:
    """Read ``Docs paths:`` from the project contract (CR-49).

    Args:
        ledger: Ledger file, used to walk up toward the project root.

    Returns:
        Path prefixes treated as documentation trees. Empty when absent.
    """
    if ledger is None:
        return []
    for base in [ledger.parent, *ledger.parents]:
        contract = base / "bug-fixer.project.md"
        if not contract.is_file():
            continue
        text = contract.read_text(encoding="utf-8", errors="replace")
        return contract_module.docs_paths(text)
    return []


def _under_docs_paths(target: str, prefixes: list[str]) -> bool:
    """Whether ``target`` sits under any declared Docs paths prefix.

    Args:
        target: Write target path as the tool spelled it.
        prefixes: Contract ``Docs paths:`` entries.

    Returns:
        ``True`` when the cleaned path matches a prefix as a path component boundary.
    """
    cleaned = target.strip().strip("\"'`").replace("\\", "/")
    for prefix in prefixes:
        norm = prefix.strip().strip("\"'`").replace("\\", "/").rstrip("/")
        if not norm:
            continue
        if cleaned == norm or cleaned.startswith(norm + "/"):
            return True
    return False


def _is_doc_write(detail: str, ledger: Path, root: Path, tool: str) -> bool:
    """Whether every target of this write is prose rather than behaviour.

    Spec §5.5 and invariant 46: `.md`, `.txt`, `.log` and the rest are data. The one exception is
    `CHANGELOG.md`, which is a claim about the change and is judged by evidence (§11a) instead.
    Contract ``Docs paths:`` names trees that also count as prose even without a listed suffix
    (TASK-090 CR-49) — a project that keeps HTML/RST under `docs/` must not be refused.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.
        root: Project directory.
        tool: Lowercased tool name.

    Returns:
        ``True`` when all targets are documentation and none is the changelog.
    """
    targets = _shell_write_destinations(detail) if tool in _SHELL_TOOLS else [detail]
    if not targets:
        return False
    doc_prefixes = _docs_paths(ledger) if ledger is not None else []
    for target in targets:
        cleaned = target.strip().strip("\"'`")
        if not cleaned:
            return False
        if _is_project_changelog_target(cleaned, root):
            return False
        if _matches_suffix(cleaned, _DOC_SUFFIXES):
            continue
        if _under_docs_paths(cleaned, doc_prefixes):
            continue
        return False
    return True


def _is_raw_dump_write(detail: str, ledger: Path, tool: str) -> bool:
    """Whether the write goes to the project's own output or backup tree.

    Invariant 45: logs are how phases 1–3 show their evidence, and §5.3 point 2 names the dump
    directory as the place for output too large for the task file. Refusing it was a gate defect:
    the agent had nowhere to put the full test output the spec tells it to record.

    `logs/**` and `backups/**` are both this tree's furniture: the first holds what a run produced, the
    second what it replaced. The operator's decision of 2026-11-29 01:59 names `backups/` as the place
    for a copy kept before an edit, which is why it is here rather than in `logs/` — a backup is not
    output, and mixing the two makes both harder to find.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.
        tool: Lowercased tool name.

    Returns:
        ``True`` when every target looks like a log or backup destination.
    """
    targets = _shell_write_destinations(detail) if tool in _SHELL_TOOLS else [detail]
    if not targets:
        return False
    dumps = _raw_dump_paths(ledger)
    root = _project_of(ledger)
    for target in targets:
        cleaned = target.strip().strip("\"'`")
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = _normalized(candidate)
        # The exemption is a **place**, not a word. `logs` used to be matched as any path component —
        # `src/logs/engine.py` was written in phase 1 because the directory was called logs (TASK-090
        # CR-13). What §5.5 protects is the project's own output trees: a top-level `logs/` or
        # `backups/`, or the directory the contract names in `Raw dumps:` — whichever contains the target.
        if any(
            resolved == tree or tree in resolved.parents
            for tree in (root / "logs", root / _BACKUP_DIRECTORY, *dumps)
        ):
            continue
        return False
    return True


def _raw_dump_paths(ledger: Path) -> list[Path]:
    """The raw-dump directories the contract names, resolved.

    Args:
        ledger: Ledger being enforced.

    Returns:
        Absolute directories; empty when the contract names none.
    """
    root = _project_of(ledger)
    for base in [ledger.parent, *ledger.parents]:
        contract = base / CONTRACT_NAME_HINT
        if not contract.is_file():
            continue
        text = contract.read_text(encoding="utf-8", errors="replace")
        match = re.search(
            r"^Raw dumps(?:\s+too large for the ledger)?:\s*(.+)$", text, re.MULTILINE | re.IGNORECASE
        )
        if not match:
            return []
        return [
            _normalized(root / item.strip().strip("`"))
            for item in match.group(1).split(",")
            if item.strip() and not item.strip().startswith("<")
        ]
    return []


def _is_project_changelog_target(
    target: str, root: Path, *, relative_to: Path | None = None
) -> bool:
    """Whether a target resolves to the root project's changelog."""
    candidate = Path(target.strip().strip("\"'`"))
    if not candidate.is_absolute():
        candidate = (relative_to or root) / candidate
    return _normalized(candidate) == _normalized(root / CHANGELOG_NAME)


def _is_git_command(detail: str) -> bool:
    """Whether a shell detail starts with git, allowing environment assignments."""
    try:
        tokens = shlex.split(detail)
    except ValueError:
        return False
    while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
        tokens.pop(0)
    return bool(tokens) and Path(tokens[0]).name == "git"


def _is_changelog_write(detail: str, tool: str, ledger: Path) -> bool:
    """Whether this call writes the project's `CHANGELOG.md`.

    Args:
        detail: Path or command from the classified call.
        tool: Lowercased tool name.
        ledger: Ledger being enforced.

    Returns:
        ``True`` when a direct write targets the root project's changelog.
    """
    if tool in _SHELL_TOOLS and _is_git_command(detail):
        return False
    root = _project_of(ledger)
    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    relative_to = Path.cwd() if tool in _SHELL_TOOLS else root
    return any(
        _is_project_changelog_target(target, root, relative_to=relative_to)
        for target in targets
    )


def _changelog_problem(args: dict[str, Any], ledger: Path) -> str:
    """Check that a `CHANGELOG.md` write is backed by evidence (§11a, invariant 49).

    Three conditions, all required, because the entry exists to tell a reader "this is done and
    proved": the run reached a verdict, the entry states its changed-lines coverage, and that
    number meets the contract's threshold. Without a coverage command the plugin cannot verify a
    `tested:` claim, and saying so is better than accepting the number on trust (§0).

    Args:
        args: Tool arguments, which carry the entry's text for a write tool.
        ledger: Ledger being enforced.

    Returns:
        A refusal message, or an empty string when the claim is supported.
    """
    contract_text = _contract_text(ledger)
    threshold = contract_module.min_coverage(contract_text)
    command = contract_module.coverage_command(contract_text)

    content = args.get("content") or args.get("new_string") or args.get("newStr") or ""
    text = ledger.read_text(encoding="utf-8", errors="replace")
    # A run with a secret still on disk cannot be declared finished: writing is what invariant 26
    # forbids, and a changelog entry is the statement "this change is done". Ordinary work stays
    # open (operator's ruling 2026-11-28 15:02: access is not refused), but the finish is.
    lingering = secret_problems(ledger, text)
    if lingering:
        return (
            "the task still holds a secret, so the change cannot be declared finished: "
            + lingering[0]
            + " Remove it first — writing the entry would record a completed change beside an "
            "unresolved leak (§10, invariant 26)."
        )
    # The verdict and the green run live beside the probe that produced them, so a split run is
    # read over its fragments — main task first, then the active sub-file's evidence.
    run = ledger_texts(ledger)
    if not re.search(r"^\*\*Verdict\.\*\*", _joined(run), re.MULTILINE):
        return (
            "`CHANGELOG.md` is written only after a probe reached a verdict (spec §11a): the "
            "entry says a change is finished, and there is no verdict in "
            f"{' or '.join(f.label for f in run.texts())} yet. Finish phase 4, record "
            "`**Verdict.**`, then write the entry."
        )
    # Two independent conditions (invariant 49). The threshold applies to *coverage*; the run
    # itself has to be green in full — "75% of tests passed" is a failing suite, not a green one.
    green_problem = _green_run_problem(run)
    if green_problem:
        return green_problem
    if not isinstance(content, str) or not content:
        # An edit that does not carry the new text cannot be checked; the gate says so rather
        # than assuming the entry is fine.
        return (
            "this edit to `CHANGELOG.md` does not carry the new text, so its `tested:` claim "
            "cannot be read. Use a write that includes the content (spec §11a)."
        )
    match = re.search(r"tested:\s*(\d{1,3})\s*%", content)
    if not match:
        # §11a: a change that touches no measurable line has nothing to measure, so the entry
        # names what did change instead of inventing a percentage. `None` means no such claim
        # was made, and then the number is still required.
        alternative = _counted_claim_problem(content, ledger)
        if alternative is None:
            return (
                f"`CHANGELOG.md` entries must state their coverage as `tested: <n>%` (spec "
                f"§11a). The threshold for this project is {threshold}%, and an entry without "
                "the number tells a reader nothing about whether the change is covered."
            )
        return alternative
    reported = int(match.group(1))
    if reported < threshold:
        return (
            f"`tested: {reported}%` is below this project's threshold of {threshold}%. The "
            "change is not covered enough to be recorded as finished: write the tests first — "
            "they are supposed to exist before the code (TDD, step 1.2) — then record the new "
            "number. A run that cannot reach the threshold returns to the probe, not to the "
            "changelog."
        )
    if not command:
        return (
            f"`tested: {reported}%` cannot be verified: the contract names no "
            "`Coverage command:`. Add one, or the number is a claim nobody checked (spec §0)."
        )
    return ""


def _docs_only_problem(content: str, ledger: Path) -> str | None:
    """Judge a ``docs_changed:`` or ``tests_changed:`` claim (§11a), or ``None``.

    Two changes have nothing to measure, for opposite reasons: documentation has no executable
    line, and a test *is* the instrument rather than the thing measured. Both name their files
    instead of inventing a percentage, and both are checked the same way, so one reader serves
    both — a second copy would drift from this one.

    Checks that need no git access (§12): the count matches the list, every listed path has the
    extension its form allows, and every listed path exists. ``tests_changed:`` gets one more,
    which does use the contract: every path is under ``Test paths:``, because a suffix cannot
    tell a test from production code.

    Args:
        content: The entry text being written.
        ledger: Ledger being enforced; its project resolves the listed paths.

    Returns:
        A refusal message, or ``None`` when no such claim is present.
    """
    return _counted_claim_problem(content, ledger)


def _counted_claim_problem(content: str, ledger: Path) -> str | None:
    """Judge a ``docs_changed:``/``tests_changed:`` claim.

    Args:
        content: The entry text being written.
        ledger: Ledger being enforced.

    Returns:
        A refusal message (possibly empty when the claim holds), or ``None`` when the entry makes
        no such claim and the caller should demand ordinary coverage instead.
    """
    for field, allowed, what in (
        ("docs_changed", _DOC_SUFFIXES, "documentation"),
        ("tests_changed", (".py", ".pyi"), "test files"),
    ):
        declaration = re.search(rf"{field}:\s*(\d+)\s*files", content)
        if declaration is None:
            continue
        problem = _counted_change_problem(content, ledger, field, allowed, what, declaration)
        if problem:
            return problem
        if field == "tests_changed":
            tests = _test_paths(ledger)
            outside = [
                path
                for path in _listed_paths(content, declaration)
                if not any(path.replace("\\", "/").startswith(prefix) for prefix in tests)
            ]
            if outside:
                return (
                    f"`tests_changed:` names {outside[0]!r}, which is not under this project's "
                    "`Test paths:`. The form is only for changes to test files: with production "
                    "code changed the entry must carry `tested: <n>%` (spec §11a)."
                )
        return ""
    return None


def _listed_paths(content: str, declaration: re.Match[str]) -> list[str]:
    """The bulleted paths that follow a ``<field>: <n> files`` declaration.

    Args:
        content: The entry text being written.
        declaration: Match of the count line.

    Returns:
        Paths in the order written, with surrounding backticks and quotes removed.
    """
    listed: list[str] = []
    for line in content[declaration.end() :].splitlines():
        item = re.match(r"^[-*]\s+(.+)$", line.strip())
        if item is None:
            if listed:
                break
            continue
        listed.append(item.group(1).strip().strip("`").strip("\"'"))
    return listed


def _counted_change_problem(
    content: str,
    ledger: Path,
    field: str,
    allowed: tuple[str, ...],
    what: str,
    declaration: re.Match[str],
) -> str:
    """Check one ``<field>: <n> files`` claim against its own list of paths.

    Args:
        content: The entry text being written.
        ledger: Ledger being enforced.
        field: The marker this claim uses, e.g. ``docs_changed``.
        allowed: Suffixes the claim may name.
        what: Human name of the category, for the refusal.
        declaration: Match of the count line.

    Returns:
        A refusal message, or an empty string when this claim holds.
    """
    declared = int(declaration.group(1))
    listed = _listed_paths(content, declaration)

    if not listed:
        return (
            f"`{field}:` must list the files it counts, one path per line (spec §11a): a number "
            "alone cannot be checked by anyone, and the list is the whole point of the form. "
            "Add the paths indented under the count."
        )
    if declared != len(listed):
        return (
            f"`{field}: {declared} files` lists {len(listed)} path(s). The count and the list "
            "must agree, or the entry tells a reader two different things (spec §11a)."
        )

    wrong_kind = [path for path in listed if Path(path).suffix.lower() not in allowed]
    if wrong_kind:
        return (
            f"`{field}:` names {wrong_kind[0]!r}, which is not {what}. This form is only for a "
            "change that touches no measurable line: with production code changed the entry must "
            "carry `tested: <n>%` and meet the threshold (spec §11a)."
        )
    root = _project_of(ledger)
    missing = [path for path in listed if not (root / path).is_file()]
    if missing:
        return (
            f"`{field}:` names {missing[0]!r}, which does not exist in the project. A path "
            "nobody can find is not evidence that a file changed (spec §11a)."
        )
    return ""


def _green_run_problem(text: str | LedgerTexts) -> str:
    """Check that the last full-suite run was green in every test (invariant 49, §11a).

    Two markers, both already written by the workflow (`ФАКТ (GREEN):` at step 4.7, and
    `ФАКТ (регрессия):` at 4.8a), so this adds no new obligation to the agent — it only stops the
    claim from being made when the evidence contradicts it.

    The distinction that matters: the coverage threshold is a number about *lines*, and this is
    about the run as a whole. A suite where 75% of tests pass is a failing suite, and a changelog
    entry saying the change is done would be false.

    **Read in run order.** The last green marker and the regression that may follow it are compared
    by position, so the fragments must be in the order the work happened — main task, then sub-files
    as the table lists them. Reading them in file-name order would let `ST-10.md` sort before
    `ST-2.md` and decide which run is "last" by spelling.

    Args:
        text: Ledger contents, or the main task plus its sub-files.

    Returns:
        A refusal message, or an empty string when the last run was fully green.
    """
    fragments = _fragments(text)
    where = " or ".join(fragment.label for fragment in fragments)
    greens: list[tuple[int, int, str]] = []
    regressions: list[tuple[int, int]] = []
    for index, fragment in enumerate(fragments):
        for match in re.finditer(r"^.*ФАКТ \(GREEN\):.*$", fragment.text, re.MULTILINE):
            greens.append((index, match.start(), match.group(0)))
        for match in re.finditer(r"^.*ФАКТ \(регрессия\):.*$", fragment.text, re.MULTILINE):
            regressions.append((index, match.start()))
    if not greens:
        return (
            "`CHANGELOG.md` needs a green full-suite run first (spec §11a, §9): record "
            f"`ФАКТ (GREEN):` at step 4.7 with the command and its result. Read {where}, and no "
            "run proves the change works yet."
        )
    last_index, last_offset, result = greens[-1]
    failed = re.search(
        r"\b(\d+\s+)?(failed|failure|failures|failing|error|errors)\b", result, re.IGNORECASE
    )
    if failed:
        return (
            "the last `ФАКТ (GREEN):` records a failing or erroring run ("
            f"`{result.strip()[:120]}`). Every test has to pass before a changelog entry: the "
            "75% threshold is about *coverage of changed lines*, not about the share of tests "
            "that passed. Fix the suite, then record the new run."
        )
    # A regression recorded after the green run means the baseline broke later: the green marker
    # is then stale evidence about a tree that no longer exists. Position in run order decides,
    # and a position is (fragment, offset) — two markers in one file still have an order.
    later = [entry for entry in regressions if entry > (last_index, last_offset)]
    if later:
        return (
            "a `ФАКТ (регрессия):` was recorded after the last green run, in "
            f"{fragments[later[-1][0]].label}, so the baseline broke and that green marker "
            "describes a tree that no longer exists (spec §9: no baseline-green test may fail). "
            "Fix the regression and run the full suite again."
        )
    return ""


def _contract_text(ledger: Path) -> str:
    """The project contract's contents, or an empty string when there is none.

    Args:
        ledger: Ledger being enforced.

    Returns:
        Contract text, empty when unreadable.
    """
    for base in [ledger.parent, *ledger.parents]:
        candidate = base / CONTRACT_NAME_HINT
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
    return ""


def _is_code_write(detail: str, ledger: Path, tool: str, *, dev_plugin: bool = False) -> bool:
    """Decide whether a write changes behaviour, and so needs a hypothesis.

    The rule is an explicit allow-list of what a run may write (§5.5), not "outside Test paths:".
    That inference was the defect: it made logs, reports and documentation look like production
    code, so a run could not record the evidence it exists to produce.

    Order matters and is deliberate:

    1. the ledger — allowed in every phase (invariant 31);
    2. the plugin's own files — allowed in every phase (invariant 48);
    3. the raw-dump directory and `logs/` — allowed in every phase (invariant 45);
    4. prose and data — allowed in every phase (invariant 46);
    5. tests — allowed in every phase: they are the measuring instrument (§1, step 1.2);
    6. everything else — code, judged by the phase.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced.
        tool: Lowercased tool name for the diagnostic.
        dev_plugin: When true, the skill tree is treated as a plugin file: the documented way to
            develop the plugin with its own gate installed (invariant 47).

    Returns:
        ``True`` when the write changes behaviour.
    """
    if not detail:
        # A write with no identifiable target cannot be shown to be harmless.
        return True

    if tool not in _SHELL_TOOLS and _addresses_ledger(detail, ledger):
        return False
    root = _project_of(ledger)
    if _is_plugin_file(detail, root, dev_plugin=dev_plugin):
        return False
    if _is_raw_dump_write(detail, ledger, tool):
        return False
    # A backup is a copy kept before an edit: writable in every phase for the same reason logs are —
    # it is what lets the agent edit without losing the previous version, and the operator named
    # `backups/` as its home (2026-11-29 01:59).
    if _is_doc_write(detail, ledger, root, tool):
        return False

    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    if not targets:
        # A write with no readable destination cannot be shown to be harmless.
        return True
    if all(_addresses_ledger(target, ledger) for target in targets):
        return False
    # §5.6: a NEW file under scripts/ or probes/ is the exit from the inline-script ban, so it is
    # allowed in every phase. An existing one is a shipped tool and stays code (checked per
    # target, because a command line may name several).
    if all(_is_new_script_target(target, ledger) for target in targets):
        return False
    tests = _require_test_paths(ledger, tool)
    for target in targets:
        normalized = target.replace("\\", "/")
        if _addresses_ledger(target, ledger):
            continue
        # Invariant 47 names the tree, not the tool that edits it: a shell write whose every
        # target is the plugin is the same act as a `Write` to it. Checked per target because a
        # command line is not a path, so a marker search over the whole string never matched.
        if _is_plugin_file(target, root, dev_plugin=dev_plugin):
            continue
        # Invariant 52's lesson applied to paths: the target is compared **where it lands**. A substring
        # match (`f"/{prefix}" in normalized`) made `../outside-a/tests/x.py` look like a test, and the
        # raw-component match in `_is_plugin_file` let `.cursor/rules/../../src/x.py` keep a marker's
        # exemption (TASK-090 CR-14/CR-15). Both are resolved once, here.
        landed = _normalized(
            Path(normalized) if Path(normalized).is_absolute() else root / normalized
        )
        if _under_a_test_path(landed, tests, root):
            continue
        return True
    return False


def _under_a_test_path(landed: Path, prefixes: list[str], root: Path) -> bool:
    """Whether a resolved target really sits under one of the contract's test prefixes.

    Args:
        landed: Resolved target path.
        prefixes: The contract's ``Test paths:`` entries, as written.
        root: Project directory the prefixes are relative to.

    Returns:
        ``True`` when the target is inside one of those directories.
    """
    for prefix in prefixes:
        directory = _normalized(Path(prefix) if Path(prefix).is_absolute() else root / prefix)
        if landed == directory or directory in landed.parents:
            return True
    return False


def _outside_project_targets(
    detail: str, ledger: Path, tool: str, *, allowed: Sequence[Path] = ()
) -> list[str]:
    """Write targets that fall outside the project the ledger belongs to.

    Spec invariant 43: the plugin works inside the open project and its subdirectories, and
    nowhere else. System directories are refused unconditionally — in every phase, including the
    probe phase — because a fix belongs to the project, and a temporary file belongs in the
    project's own dump directory rather than in `/tmp`. A person who needs a system file changed
    does that themselves; the agent prints the command.

    Args:
        detail: Path or command from the classified call.
        ledger: Ledger being enforced; its project is the boundary.
        tool: Lowercased tool name.
        allowed: Proved paths from the active task's operator-approved block. A target under
            one of them is no longer "outside" for this boundary check; system trees still are.

    Returns:
        Targets outside the project, in command order. Empty when every target is inside.
    """
    root = _project_of(ledger)
    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    outside: list[str] = []
    for target in targets:
        # A target taken from a command line may carry the shell's quoting; the path is inside.
        cleaned = target.strip().strip("\"'`")
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            # Relative **to the project**, and then resolved rather than trusted: `../outside/x` is
            # relative and outside. Skipping every relative target on the reasoning that it is "inside
            # by definition" made the boundary a spelling rule — measured 2026-11-30 (TASK-090 CR-51).
            candidate = root / candidate
        resolved = _normalized(candidate)
        if resolved == root or root in resolved.parents:
            continue
        # System trees are refused even when an operator listed them (TASK-120).
        if _allowlist_module().is_system_tree(resolved):
            outside.append(cleaned)
            continue
        if any(resolved == path or path in resolved.parents for path in allowed):
            continue
        outside.append(cleaned)
    return outside


def _project_of(ledger: Path) -> Path:
    """The project directory a ledger belongs to.

    The contract's own directory is the boundary, not the ledger's: a ledger may live in
    `tasks/` or in `docs/bugs/`, and the ban is about the project.

    Args:
        ledger: Ledger being enforced.

    Returns:
        Resolved project directory.
    """
    for base in [ledger.parent, *ledger.parents]:
        if (base / CONTRACT_NAME_HINT).is_file():
            return _normalized(base)
    return _normalized(ledger.parent)


def _normalized(path: Path) -> Path:
    """Resolve a path for comparison without requiring it to exist.

    `Path.resolve` is not usable alone: a write target usually does not exist yet, and on macOS
    a symlinked `/tmp` would compare unequal to `/private/tmp`. Resolving the parent chain and
    re-attaching the name keeps the comparison stable for both cases.

    Args:
        path: Path as written.

    Returns:
        Absolute, symlink-resolved path.
    """
    absolute = path if path.is_absolute() else Path.cwd() / path
    try:
        return absolute.resolve()
    except OSError:
        return absolute.parent.resolve() / absolute.name


def _unblocks_setup(tool: str, args: dict[str, Any], root: Path) -> bool:
    """Whether this call is setup work that a missing contract must not block.

    Two writes keep the refusal from becoming a lockout:

    * **the contract itself** — otherwise the gate demands a file and refuses the write that
      creates it;
    * **the plugin's own installed tree** — the documented install copies the skill into the
      project, and a project that has not been initialised yet is exactly where that happens.

    Everything else is refused: a gate that opened arbitrary writes "while setting up" would be
    the silent gate again under another name.

    Args:
        tool: Lowercased tool name.
        args: Tool arguments.
        root: Project directory.

    Returns:
        ``True`` when every write target is one of those two.
    """
    try:
        is_write, detail = _is_write_attempt(tool, args)
    except (UnknownToolError, UnreadableCommandError):
        return False
    if not is_write or not detail:
        return False

    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    if not targets:
        return False
    return all(_is_setup_target(target, root) for target in targets)


def _is_setup_target(target: str, root: Path) -> bool:
    """Whether one write target is the contract or the plugin's installed tree.

    Args:
        target: Path from the tool call, absolute or relative to the project.
        root: Project directory.

    Returns:
        ``True`` when the target is setup rather than work.
    """
    path = Path(target).expanduser()
    if not path.is_absolute():
        path = root / path
    parts = path.parts

    if path.name == CONTRACT_NAME_HINT:
        return True
    # The installer writes into a skills directory of its own choosing per harness; matching the
    # directory names keeps this independent of which harness is being installed for.
    if "skills" in parts and "bug-fixer" in parts:
        return True
    # Creating the ledger itself: the contract names where findings go, and until that file
    # exists there is no run to enforce. Only a path matching the contract's own pattern counts,
    # so this cannot be used to write arbitrary files in the project.
    contract = _find_contract(root)
    if contract is None:
        return False
    pattern = _contract_ledger_pattern(contract)
    if not pattern:
        return False
    return _matches_ledger_pattern(path, pattern)


def _is_ledger_admin_target(target: str, root: Path) -> bool:
    """Whether a write creates or maintains a ledger under the operator's dev-plugin consent.

    The terminal-ledger check no longer fails closed with the flag, so setup writes that were
    previously reachable only through the missing-contract window need an explicit path here.
    Only ledger administration is covered: the contract, matching task files, the mirror and
    selector directories, and the plugin's own tree. The run journal stays gate-owned.
    """
    path = Path(target.strip().strip("\"'`")).expanduser()
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if path.name.endswith(".bugfixer.jsonl"):
        return False
    if _is_setup_target(target, root):
        return True
    selector_dir = (root / ".dg_bug_fixer").resolve()
    return selector_dir in path.parents


def _is_dev_plugin_ledger_write(
    tool: str, args: dict[str, Any], root: Path, mcp_servers: Sequence[str] = ()
) -> bool:
    """Whether this is a ledger-administration write permitted by ``--dev-plugin``."""
    try:
        is_write, detail = _is_write_attempt(tool, args, mcp_servers=mcp_servers)
    except (UnknownToolError, UnreadableCommandError):
        return False
    if not is_write or not detail:
        return False
    targets = _shell_write_targets(detail) if tool in _SHELL_TOOLS else [detail]
    return bool(targets) and all(_is_ledger_admin_target(target, root) for target in targets)


def _matches_ledger_pattern(path: Path, pattern: str) -> bool:
    """Whether a path is the file the contract names as its ledger.

    Args:
        path: Candidate file, absolute.
        pattern: Glob from the contract's ``Task/bug file:``.

    Returns:
        ``True`` when the name matches the glob and the directory is where the pattern points.
    """
    from fnmatch import fnmatch  # noqa: PLC0415 — one call site

    if not fnmatch(path.name, Path(pattern).name):
        return False
    pattern_dir = Path(pattern).parent
    if not pattern_dir.parts:
        return True
    return pattern_dir.as_posix() in path.as_posix()


def _contract_placeholders(root: Path) -> list[str]:
    """Problems in the contract's *content*, not in finding its ledger.

    Two kinds, and both mean the contract cannot be followed as written:

    * a required field is still a ``<…>`` placeholder — the agent would be obeying a template;
    * the contract was never verified — its values were derived from the filesystem, so the test
      command may not exist and the search tools may not be callable. Phase 1 would then record a
      baseline from a command that fails to start.

    A contract written before the marker existed counts as unverified: assuming its absence means
    "trusted" is a guess, and §0 forbids guesses.

    Args:
        root: Project directory.

    Returns:
        Refusal messages, empty when the contract is complete and confirmed.
    """
    contract = _find_contract(root)
    if contract is None:
        return []
    text = contract.read_text(encoding="utf-8", errors="replace")
    problems: list[str] = []
    for name in ("Full suite", "Test paths", "Task/bug file", "Search"):
        match = re.search(
            rf"^[ \t>*-]*{re.escape(name)}[ \t]*:[ \t]*(.+)$", text, re.MULTILINE | re.IGNORECASE
        )
        if match is None:
            continue
        if match.group(1).strip().startswith("<"):
            problems.append(
                f"`{name}:` in {contract.name} is still a template placeholder "
                f"({match.group(1).strip()}). "
            )
    if problems:
        return problems

    verified = contract_module.verified_by(text)
    if not contract_module.is_verified(text):
        state = "missing" if not verified else f"`{verified}`"
        return [
            f"{contract.name} has not been verified: `Contract verified by:` is {state}. Its "
            "values were derived from the filesystem, so nobody has run the test command or "
            "checked that the search tools exist. Follow `references/init.md` — run the command, "
            "confirm the tool names — then replace that line with who confirmed it and when. "
        ]

    if not contract_module.has_suite(text):
        # The contract is valid and confirmed, but the project has no suite. §1 needs a baseline
        # and §6 makes the command mandatory, so this stops the run while the user can still
        # choose — after a failing test is written, the same discovery costs an attempt.
        return [
            "`Full suite:` is `none`: this project has no full test suite, so a run cannot record "
            "a baseline (step 1.4) or compare before and after (step 4.7). Configure the suite "
            "and verify the contract again. Tell the user, and offer these three options, best "
            "first: (1) add a test suite — propose three concrete options for this project "
            "(framework, first test, command) before they choose; (2) if a suite exists under a "
            "command `bugfixer init` could not detect, put it in `Full suite:` and run it once; "
            "(3) if a suite cannot be added now, do not use this plugin for this bug — a run "
            "without a baseline cannot prove it fixed anything. "
        ]
    return problems


def _read_event() -> dict[str, Any]:
    """Read the harness payload from stdin.

    Empty stdin is ``{}``: a manual run with no payload, which the caller may then
    treat as "no run active". Non-JSON on stdin is an error, not an empty event —
    swallowing it would let a corrupt payload read as "gate inactive" and allow
    every write in an active run.

    Returns:
        Parsed payload, or an empty dict when stdin is empty.

    Raises:
        UnreadablePayloadError: When stdin holds something that is not a JSON object.
    """
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise UnreadablePayloadError(f"stdin is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise UnreadablePayloadError(f"stdin is a {type(parsed).__name__}, not a JSON object")
    return parsed


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code: 0 to allow, 2 to deny.
    """
    parser = argparse.ArgumentParser(
        prog="bugfixer_gate.py",
        description="Deny bug-fixer rule violations from an agent hook.",
    )
    parser.add_argument(
        "--ledger",
        default=None,
        help=(
            "ledger file; omit to discover it from the project contract's "
            "`Task/bug file:` pattern in the hook's working directory"
        ),
    )
    parser.add_argument(
        "--dev-plugin",
        action="store_true",
        help=(
            "allow edits to the plugin's own skill tree (skills/bug-fixer/**). For developing "
            "the plugin with its own gate installed; never part of a normal run (invariant 47)"
        ),
    )
    args = parser.parse_args(argv)

    try:
        event = _read_event()
        # Decoded **inside** this handler: `_tool_input` raises `UnreadablePayloadError` for a payload
        # whose arguments are a string that is not JSON, or that parses to a non-object — and it used to
        # sit outside the `try`, so that shape printed a traceback and exited 1 with no verdict at all
        # (TASK-090 CR-20). `run-gate.sh` says any code other than 2 fails open.
        tool = _tool_name(event)
        tool_args = _tool_input(event)
    except UnreadablePayloadError as exc:
        _fail_closed(f"cannot read the hook payload: {exc}")

    try:
        ledger = _resolve_ledger(event, args.ledger, dev_plugin=args.dev_plugin)
    except (ContractMissingError, LedgerNotFoundError) as exc:
        # A project that cannot be configured is not "no run under way": the plugin has been
        # wired here and cannot do its job, so it says why and stops (spec §0). Two writes stay
        # open, because refusing them would make the refusal a lockout: creating the contract,
        # and the installer writing its own tree.
        if _unblocks_setup(tool, tool_args, _project_root(event)):
            _emit(Verdict(allow=True))
            return EXIT_ALLOW
        # §5.6: environment setup — including dependency installation — happens during
        # initialisation, so these forms are open while the contract is still `not yet`.
        # See `_is_env_setup_window` for why the scope is the environment, not the linter alone.
        if _is_env_setup_window(tool, tool_args):
            _emit(Verdict(allow=True))
            return EXIT_ALLOW
        # TASK-102.3: LedgerNotFoundError (ambiguous mtime, empty pattern, all retired) used to
        # deny *every* tool, including read-only RAG MCP. Writes and remote-mutating MCP stay
        # fail-closed; reads and retrieval MCP may proceed without a selected ledger.
        # ContractMissingError still fails closed: without a contract there is no run (§0).
        if isinstance(exc, LedgerNotFoundError) and _allowed_without_ledger(
            tool, tool_args, mcp_servers=_declared_mcp_servers(event)
        ):
            _emit(Verdict(allow=True))
            return EXIT_ALLOW
        _fail_closed(str(exc))
    if args.ledger and ledger is None:
        # The adapter names a ledger explicitly, so a missing one is a broken
        # install, not "no run active". Treating it as inactive disables the gate
        # silently for the whole run.
        _fail_closed(
            f"--ledger {args.ledger} does not exist; the adapter is pointed at a file "
            "that is not there"
        )

    # A contract whose fields are still `<…>` is a contract nobody has read: the agent would be
    # following instructions that say "<e.g. make test>". Checked here rather than in discover,
    # because it is about the contract's content, not about finding the ledger.
    contract_problems = _contract_placeholders(_project_root(event))
    if contract_problems:
        if _unblocks_setup(tool, tool_args, _project_root(event)):
            _emit(Verdict(allow=True))
            return EXIT_ALLOW
        if _is_env_setup_window(tool, tool_args):
            _emit(Verdict(allow=True))
            return EXIT_ALLOW
        # The message already ends with what to do; appending a generic "fill it in" would fit
        # placeholders and mislead here, where the field is filled and the project is the problem.
        _fail_closed(contract_problems[0].rstrip())
    # TASK-101: the flag is the operator's consent to work on the guard. With a terminal ledger
    # now active, creating or selecting the next ledger would otherwise be refused by phase 5.
    if args.dev_plugin and _is_dev_plugin_ledger_write(
        tool, tool_args, _project_root(event), _declared_mcp_servers(event)
    ):
        _emit(Verdict(allow=True))
        return EXIT_ALLOW
    verdict = decide(
        ledger=ledger,
        tool=tool,
        args=tool_args,
        dev_plugin=args.dev_plugin,
        mcp_servers=_declared_mcp_servers(event),
    )
    _emit(verdict)
    return EXIT_ALLOW if verdict.allow else EXIT_DENY


if __name__ == "__main__":
    raise SystemExit(main())
