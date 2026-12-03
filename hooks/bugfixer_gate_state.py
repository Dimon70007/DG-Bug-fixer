#!/usr/bin/env python3
"""Phase state machine for a bug-fixer ledger (TASK-081 ST-2, TASK-085 G-2).

The ledger records findings; it cannot say which phase the run is in, and a hook
cannot infer it. This CLI owns the *transitions* between phases and appends each one to
the run journal — the only place the phase is recorded (spec §5.4, invariant 34):

    bugfixer_gate_state.py <ledger>                                   # print state
    bugfixer_gate_state.py <ledger> advance 2 --evidence "BASELINE: 1652/1654"
    bugfixer_gate_state.py <ledger> advance 3 --edge DEEPEN_SAME --evidence "..."
    bugfixer_gate_state.py <ledger> status PARTIAL
    bugfixer_gate_state.py <ledger> edges                             # list the eight

**Edges are named, not numbered.** Two different reasons lead from probe back to
research — ``QUEUE_EXHAUSTED`` (refuted, nothing left to probe) and ``DEEPEN_SAME``
(partially right, deepen this one). Keyed by ``(from, to)`` those two would
silently overwrite each other and the second meaning would exist only on paper, so
the key is the name and the phase pair is a field.

A phase is not a free variable: every edge carries a precondition read from the
ledger, and a refusal names the missing marker rather than saying "illegal".

Markers are anchored at the start of a line. A ledger that *describes* a marker
must not satisfy it: the same defect that made a prose mention of
``STATUS: BLOCKED`` block a finished task.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Final, NamedTuple

# The record format — marker strings, record shape, the subtask table — belongs to `lib/bugfixer`, which this
# module may import directly: the dependency runs one way (hooks -> lib) and the gate is loaded by path only.
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT / "lib"))

from bugfixer import ledger_texts as _lib_texts  # noqa: E402

STATE_SUFFIX: Final[str] = ".bugfixer.jsonl"
"""Kept for callers that build the path themselves; the format lives in the journal module."""
VALID_PHASES: Final[tuple[int, ...]] = (1, 2, 3, 4, 5)
VALID_STATUSES: Final[tuple[str, ...]] = (
    "RUNNING",
    "BLOCKED",
    "DONE",
    "PARTIAL",
    "LIMIT_REACHED",
)

#: Marker-line prefix: list/quote/emphasis marks, but deliberately not ``|``, so a
#: table row cannot satisfy a precondition (invariant 17b).
M: Final[str] = r"^[ \t>*_-]{0,8}"

#: Optional per-ledger opt-out of the Phase-1 write ban, for ledgers that are not
#: bug-fix runs (tooling tasks). Anchored, like every other marker.
_PHASE_GATE_OFF_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}Phase gate:[ \t]*off\b", re.MULTILINE | re.IGNORECASE
)

#: A reproduction exists: a failing test was written and observed red.
_RED_TEST_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t>*_-]{0,8}(?:FAILING TEST|RED TEST|RED):", re.MULTILINE
)

#: The full-suite baseline was recorded before any change.
_BASELINE_RE: Final[re.Pattern[str]] = re.compile(M + r"BASELINE:", re.MULTILINE)

#: A clarification question pair from step 0.3.
_CLARIFICATION_Q_RE: Final[re.Pattern[str]] = re.compile(M + r"Q:", re.MULTILINE)

#: Fewer than three answers, with the gap named instead (step 0.3a).
_CLARIFICATION_GAP_RE: Final[re.Pattern[str]] = re.compile(M + r"Clarification gap:", re.MULTILINE)

#: Headless runs state assumptions instead of asking (step 0.4).
_ASSUMPTION_RE: Final[re.Pattern[str]] = re.compile(M + r"Assumption:", re.MULTILINE)

#: Phase 3 records that merging was checked, even when nothing was merged.
_MERGE_RE: Final[re.Pattern[str]] = re.compile(M + r"Merge:", re.MULTILINE)

#: A probe that reached a code change.
_ATTEMPT_RE: Final[re.Pattern[str]] = re.compile(M + r"Attempt\s+\d+\s+consumed\b", re.MULTILINE)

#: Proof that the target tests failed before the fix.
_RED_FACT_RE: Final[re.Pattern[str]] = re.compile(M + r"ФАКТ \(RED\):", re.MULTILINE)

#: Proof that the full suite is green after the fix.
_GREEN_FACT_RE: Final[re.Pattern[str]] = re.compile(M + r"ФАКТ \(GREEN\):", re.MULTILINE)

#: Logs collected in this cycle — without them "the mechanism is absent" is a guess.
_LOGS_FACT_RE: Final[re.Pattern[str]] = re.compile(M + r"ФАКТ \(логи\):", re.MULTILINE)

#: The bug nature, needed to tell a fixed flake from a fixed bug.
_BUG_RE: Final[re.Pattern[str]] = re.compile(M + r"Bug:[ \t]*(?:stable|flaky)\b", re.MULTILINE)

#: The diff was scanned; step 4.6a cannot be inferred from the diff itself.
_SECRETS_RE: Final[re.Pattern[str]] = re.compile(M + r"Secrets scan:", re.MULTILINE)

#: A named reason why one target test is enough.
_CORNER_RE: Final[re.Pattern[str]] = re.compile(M + r"Corner cases:[ \t]*none\b", re.MULTILINE)

#: Numeric progress: baseline, after, expected on the same line.
_DELTA_RE: Final[re.Pattern[str]] = re.compile(M + r"ФАКТ \(дельта\):", re.MULTILINE)

#: A named baseline test that the probe broke.
_REGRESSION_RE: Final[re.Pattern[str]] = re.compile(M + r"ФАКТ \(регрессия\):", re.MULTILINE)

#: The probe's changes were rolled back; lost without a line saying so.
_REVERT_RE: Final[re.Pattern[str]] = re.compile(M + r"Revert:", re.MULTILINE)

#: What a return to research learned.
_NEW_INFO_RE: Final[re.Pattern[str]] = re.compile(M + r"NEW INFORMATION:", re.MULTILINE)

#: The agent named the criterion when two metrics disagreed (step 4.7a).
_RESOLUTION_RE: Final[re.Pattern[str]] = re.compile(M + r"Resolution:", re.MULTILINE)

#: The active-hypothesis pointer. Defined here as well as in the gate because the phase-2 filter needs it and
#: the gate imports *this* module, not the other way round; `test_the_two_active_hypothesis_patterns_agree`
#: holds the two spellings together.
_WORKING_ON_RE: Final[re.Pattern[str]] = re.compile(M + r"Working on:\s*(H\d+)\s*$", re.MULTILINE)

#: A markdown table row, to find the §11 results table header.
_TABLE_ROW_RE: Final[re.Pattern[str]] = re.compile(r"^\|.*\|[ \t]*$", re.MULTILINE)

#: A number, for counting the delta triple.
_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"-?\d+(?:\.\d+)?")

#: The marker-line patterns of a record, by the name a reader knows them by. **One table**, built from the
#: constants above rather than restated: the phase-2 filter walks it, so a marker this module enforces is a
#: class in the filter, and a class that matches nothing on a real fixture is decoration to delete (ST-6 Q3).
#: A filter that named four field rows — the version this replaces — drops the fifth the day a record grows one.
LITERAL_MARKERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("attempt", _ATTEMPT_RE),
    ("working on", _WORKING_ON_RE),
    ("fact red", _RED_FACT_RE),
    ("fact green", _GREEN_FACT_RE),
    ("fact logs", _LOGS_FACT_RE),
    ("fact delta", _DELTA_RE),
    ("fact regression", _REGRESSION_RE),
    ("bug nature", _BUG_RE),
    ("revert", _REVERT_RE),
    ("secrets scan", _SECRETS_RE),
    ("corner cases", _CORNER_RE),
    ("merge", _MERGE_RE),
    ("new information", _NEW_INFO_RE),
    ("red test", _RED_TEST_RE),
    ("baseline", _BASELINE_RE),
)

#: The record format's own lines, as classes: a record's or hypothesis's heading, its `#### Records` list, its
#: verdict bullets, its `| Field | Value |` table (kept whole, by position), and the results-table header —
#: which is what :func:`results_table_present` reads, since its **columns** are the contract, not its rows.
#:
#: Compiled with ``MULTILINE`` even though the filter walks line by line: `^`/`$` must mean the same thing
#: whether a caller applies a class to one line or to a whole fragment, and a pattern that only worked inside
#: the walk would answer "kept nothing" to a test that asked about the text.
FORMAT_CLASSES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("record or hypothesis heading", re.compile(r"^#{3,4}\s+(?:F|H)\d+\s+—\s+.+$", re.MULTILINE)),
    ("records list heading", re.compile(r"^####\s+Records\s*$", re.MULTILINE)),
    ("verdict bullet", re.compile(r"^[ \t]*[-*][ \t]+F\d+[ \t]*→[ \t]*[A-Z][A-Z ]*", re.MULTILINE)),
    ("field table header", re.compile(r"^\|\s*Field\s*\|\s*Value\s*\|", re.MULTILINE)),
    ("field table rule", re.compile(r"^\|[-\s:|]+\|$", re.MULTILINE)),
    ("results table header", re.compile(r"^\|.*\bДо\b.*\bПосле\b.*\bПорог\b.*\bВывод\b", re.MULTILINE)),
)

#: Index of the field-table header in :data:`FORMAT_CLASSES`; the walk needs the table's first line by name.
_FIELD_HEADER: Final[int] = 3

#: A record block: `### H<n>` / `### F<n>` up to the next level-2/3 heading. The same shape `parse_records` uses,
#: so a block kept by the filter is exactly a block a reader parses.
_RECORD_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    r"^### (?:H|F)\d+\s+—.*?(?=^#{2,3} |\Z)", re.MULTILINE | re.DOTALL
)

#: An evidence line, wherever it is written: the five literal evidence markers the gate already matches, joined.
#: Built from those constants rather than written as a sixth literal — a new `ФАКТ (` pattern in this module would
#: be a marker the language audit has to publish, and this is not a marker but the set of them.
_EVIDENCE_RE: Final[re.Pattern[str]] = re.compile(
    M + r"(?:" + "|".join(
        re.escape(marker)
        for marker in ("ФАКТ (RED):", "ФАКТ (GREEN):", "ФАКТ (логи):", "ФАКТ (дельта):", "ФАКТ (регрессия):")
    ) + ")",
    re.MULTILINE,
)


#: A hypothesis block: `### H<n>` to the next level-2/3 heading.
_HYPOTHESIS_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    r"^### H\d+\s+—.*?(?=^#{2,3} |\Z)", re.MULTILINE | re.DOTALL
)

#: The counter and the pointer, the two markers phase 2 reads outside the blocks.
_ROUTE_MARKERS_RE: Final[re.Pattern[str]] = re.compile(
    M + r"(?:Attempt\s+\d+\s+consumed\b|Working on:\s*H\d+\s*$)", re.MULTILINE
)

#: A probe block's **heading and field table**, without its results table or its prose. The verdict a phase-2 read
#: needs lives in the `Outcome` row, so the table is the unit; the rows below it are phase 3's evidence.
_PROBE_FIELDS_RE: Final[re.Pattern[str]] = re.compile(
    r"^### F\d+\s+—[^\n]*\n(?:\|[^\n]*\n)+", re.MULTILINE
)

#: The verdict bullets of a `#### Records` list, which derive a hypothesis's status.
_VERDICT_BULLET_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ \t]*[-*][ \t]+F\d+[ \t]*→[ \t]*[A-Z][A-Z ]*.*$", re.MULTILINE
)


def route_record_text(text: str) -> str:
    """The part of a sub-file phase 2 reads: the hypotheses, the verdicts and the counters.

    Phase 2 answers two questions — *is there an attempt already?* and *is there a hypothesis?* — and both are
    computable from less than the whole record. Four classes, and the third was found by measurement rather than
    by reading the guard: a first version kept only the hypothesis blocks and the verdict bullets, and
    `verdict_of_last_probe` returned empty, because the verdict lives in a probe's `Outcome` row
    (`probes/st7_phase2_hypotheses.py`, `rc=0`, 19-20% cheaper than the full record format with every answer
    identical).

    What it drops — on purpose — is the evidence: results-table rows, `ФАКТ` lines, prose. Phase 3 reads those.

    Args:
        text: One fragment.

    Returns:
        The kept parts, in order.
    """
    parts = [
        "\n\n".join(match.group(0).rstrip() for match in _HYPOTHESIS_BLOCK_RE.finditer(text)),
        "\n".join(match.group(0).strip() for match in _VERDICT_BULLET_RE.finditer(text)),
        "\n\n".join(match.group(0).rstrip() for match in _PROBE_FIELDS_RE.finditer(text)),
        "\n".join(match.group(0).strip() for match in _ROUTE_MARKERS_RE.finditer(text)),
    ]
    return "\n\n".join(part for part in parts if part)


def record_blocks(text: str) -> str:
    """The record blocks of one fragment plus every evidence line written outside one, all whole.

    Whole is the point: a report quotes the results table's rows and rests on the reasoning inside a record, so
    this is the unit the decision reads — unlike :func:`filter_record_text`, which keeps line classes and drops
    rows because phase 2 only needs two answers.

    **Why the orphan evidence lines are kept although the corpus has none.** `probes/st7_plans_by_phase.py`
    measured **zero** `ФАКТ` lines outside a record in ten record-carrying files, so `records+fact` costs exactly
    what `records` costs there — the insurance is free, and without it a probe that wrote `ФАКТ (GREEN):` after
    a `##` heading would have its evidence dropped and `PROVEN` would refuse a run that is actually green.

    Args:
        text: One fragment.

    Returns:
        The blocks in reading order, then the orphan evidence lines; empty when there is neither.
    """
    blocks = [match.group(0).rstrip() for match in _RECORD_BLOCK_RE.finditer(text)]
    spans = [(match.start(), match.end()) for match in _RECORD_BLOCK_RE.finditer(text)]
    orphans = [
        match.group(0).strip()
        for match in _EVIDENCE_RE.finditer(text)
        if not any(start <= match.start() < end for start, end in spans)
    ]
    parts = ["\n\n".join(blocks), "\n".join(orphans)]
    return "\n\n".join(part for part in parts if part)


def phase2_line_classes() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """The line classes the phase-2 filter keeps, by name.

    One table for the filter and the markers together, so a marker added to the format is a class in the
    filter: that is what makes it a rule over the record format rather than a pattern fitted to one record
    (ST-6 Q3, measured — `probes/phase6_phase2_filter_rule.py`).

    Returns:
        ``(name, pattern)`` pairs: the format's own classes first, then one per literal marker.
    """
    return (*FORMAT_CLASSES, *LITERAL_MARKERS)


def filter_record_text(text: str) -> str:
    """Keep the lines the record format defines, drop the prose around them.

    The one piece of state is whether the walk is inside a ``| Field | Value |`` table: entered by the header,
    left by the first line that is not a row. Everything else is a line class.

    Args:
        text: One fragment's contents.

    Returns:
        The reduced text, original order preserved.
    """
    kept: list[str] = []
    in_table = False
    for line in text.splitlines():
        if in_table:
            if line.startswith("|"):
                kept.append(line)
                continue
            in_table = False
        if FORMAT_CLASSES[_FIELD_HEADER][1].match(line):
            in_table = True
            kept.append(line)
            continue
        if any(pattern.match(line) for _name, pattern in phase2_line_classes()):
            kept.append(line)
    return "\n".join(kept)


def _load_gate() -> ModuleType:
    """Load the gate module for its ledger readers.

    The readers live in one module and are used from two: a second copy of the
    parser would drift from the first, and then the gate and the state machine
    would disagree about the same ledger.

    Returns:
        The imported ``bugfixer_gate`` module.
    """
    path = Path(__file__).resolve().with_name("bugfixer_gate.py")
    spec = importlib.util.spec_from_file_location("bugfixer_gate_shared", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load ledger readers from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ledger_readers: Final[ModuleType] = _load_gate()
"""Shared readers: attempts, hypotheses, records, the active hypothesis."""

#: The journal owns the record format, so the CLI and the gate cannot disagree about it.
_journal = ledger_readers.journal

#: The subtask-table helpers. Imported through the gate's own module rather than directly, for the same
#: reason every other reader is: the gate is loaded by path, and a second copy of a module is a second
#: answer to the same question.
texts_module = ledger_readers.texts_module

#: The marker that says "this run is on this row now"; at most one row per ledger.
IN_WORK_MARKER: Final[str] = texts_module.IN_WORK_MARKER


def __getattr__(name: str):
    """Re-export the shared ledger readers, including the split-ledger types.
    The state CLI uses ``ledger_readers.<name>`` rather than importing the names directly: the gate
    module is loaded by path, so a direct ``from`` would bind a second copy of the dataclasses and
    ``isinstance`` would then disagree with the gate about the same object.

    Args:
        name: Attribute asked for.

    Returns:
        The gate module's attribute.

    Raises:
        AttributeError: When the gate has no such attribute.
    """
    return getattr(ledger_readers, name)


class Refusal(NamedTuple):
    """A refused transition, with the reason the agent needs to act on."""

    reason: str


def load(ledger: Path) -> dict[str, Any]:
    """Load the run state from the journal's last records.

    Args:
        ledger: Ledger file.

    Returns:
        State mapping with ``phase``, ``status``, and ``transitions``.

    Raises:
        SystemExit: If the journal exists but a record cannot be read.
    """
    try:
        return _journal.state_of(ledger)
    except _journal.JournalError as exc:
        print(f"bugfixer-state: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def count_markers(pattern: re.Pattern[str], ledger_text: str | "ledger_readers.LedgerTexts") -> int:
    """Count anchored occurrences of a marker.

    Args:
        pattern: Anchored marker pattern.
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Number of matches over the whole run.
    """
    if isinstance(ledger_text, ledger_readers.LedgerTexts):
        return sum(len(pattern.findall(fragment.text)) for fragment in ledger_text.texts())
    return len(pattern.findall(ledger_text))


# --- ledger-derived facts ----------------------------------------------------


def verdict_of_last_probe(ledger_text: str | "ledger_readers.LedgerTexts") -> str:
    """Verdict keyword of the most recent probe record in the run.

    Read over the whole run, in reading order: after `NEXT_IN_QUEUE` the marker has already moved to
    a hypothesis in another sub-file, while the refutation that justified the move is still in the
    file it was proved in. Narrowing this to the active file made that legitimate move impossible —
    measured, on the split fixture of `test_bugfixer_fsm_split_v3.py`.

    What keeps a finished subtask's verdict from proving the open one is `PROVEN`'s own check: the
    last probe must have been made in the active subtask.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        ``CONFIRMED``, ``REFUTED``, ``PARTIALLY``, ``DEGRADED``, or empty.
    """
    probes = [record for record in ledger_readers.parse_records(ledger_text) if record.kind == "probe"]
    if not probes:
        return ""
    outcome = probes[-1].outcome.upper()
    for keyword in ("CONFIRMED", "REFUTED", "PARTIALLY", "DEGRADED"):
        if keyword in outcome:
            return keyword
    return ""


def last_probe(ledger_text: str | "ledger_readers.LedgerTexts"):
    """The most recent ``Kind: probe`` record in the run.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        The record, or ``None`` when no probe has been made.
    """
    probes = [record for record in ledger_readers.parse_records(ledger_text) if record.kind == "probe"]
    return probes[-1] if probes else None


def attempt_count(ledger_text: str | "ledger_readers.LedgerTexts") -> int:
    """Attempts that reached a code change, or ``-1`` when a reset is unauthorized.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        The count, or ``-1`` when the ledger holds an agent-written reset.
    """
    try:
        return ledger_readers.count_attempts(ledger_text)
    except ledger_readers.CounterResetError:
        return -1


def _journal_subtask_disagreement(
    text: "ledger_readers.LedgerTexts", last_advanced: str
) -> str | None:
    """Whether the table and the journal name different subtasks, in one line.

    The table says where the run is (`🔄`); the journal says where it has been, as `advance` records, and its
    `subtask` field is a visit count — not a second answer to the same question (ST-6 Q2). So a disagreement
    cannot be reconciled by preferring one: the table is right about intent and the journal about history, and
    either choice made silently is a wrong one.

    Args:
        text: The run's fragments, with the active subtask already resolved.
        last_advanced: ``ST-<k>`` of the last `advance` this run made, or empty when there is none.

    Returns:
        A sentence naming both ids, or ``None`` when they agree or when either side is silent.
    """
    table_says = text.active
    journal_says = last_advanced
    if not table_says or not journal_says or table_says == journal_says:
        return None
    return (
        f"{text.main.label} marks `{table_says}` in work (`{IN_WORK_MARKER}`), but the "
        f"journal's last advance was made for `{journal_says}`. The table is the pointer and the journal is "
        "the history, so this is a marker moved without the run moving, or the reverse — decide which "
        "one happened and correct it. `bugfixer state <ledger> subtasks` prints both."
    )


def subtask_disagreement(ledger: Path, text: "ledger_readers.LedgerTexts") -> str | None:
    """Whether the table and the journal name different subtasks, reading the journal itself.

    The one public entry: a caller that passed a `last_advanced` it guessed would be comparing the table with
    its own guess, which is the drift this check exists to catch.

    Args:
        ledger: The task file, whose journal holds the advance history.
        text: The run's fragments, with the active subtask already resolved.

    Returns:
        A sentence naming both ids, or ``None`` when they agree, when either side is silent, or when the
        journal cannot be read (an unstarted run has no journal, and that is not a disagreement).
    """
    try:
        events = _journal.read_events(ledger)
    except _journal.JournalError:
        return None
    advances = [
        str(record.get("subtask") or "")
        for record in events
        if record.get("event") == "advance" and record.get("subtask")
    ]
    return _journal_subtask_disagreement(text, advances[-1] if advances else "")


def active_hypothesis_id(ledger_text: str | "ledger_readers.LedgerTexts") -> str:
    """Active hypothesis, or ``"?"`` when the marker is ambiguous.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.

    Returns:
        Hypothesis id, ``""`` when absent, ``"?"`` when two markers exist in the active file, or
        ``"!"`` when no subtask row is open — a distinct value, because "no marker" and "no subtask
        to put a marker in" need different advice.
    """
    try:
        return ledger_readers.active_hypothesis(ledger_text)
    except ledger_readers.AmbiguousMarkerError:
        return "?"
    except ledger_readers.NoOpenSubtaskError:
        return "!"


def results_table_present(body: str) -> bool:
    """Whether a §11 results table with its required columns is present.

    The table is the only marker that is a table on purpose: its *columns* are the
    contract (``До``, ``После``, ``Порог``, ``Вывод``), not its first cell.

    Args:
        body: Record body.

    Returns:
        ``True`` when a header row carries every required column.
    """
    for row in _TABLE_ROW_RE.findall(body):
        normalized = row.lower()
        if all(column in normalized for column in ("до", "после", "порог", "вывод")):
            return True
    return False


def _rank_of(ledger_text: str | "ledger_readers.LedgerTexts", hypothesis_id: str) -> int:
    """Rank of a hypothesis, or ``0`` when absent or unranked.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        hypothesis_id: Hypothesis id.

    Returns:
        The rank, or ``0``.
    """
    hypothesis = ledger_readers.parse_hypotheses(ledger_text).get(hypothesis_id)
    return hypothesis.rank if hypothesis else 0


# --- guards ------------------------------------------------------------------


def _label(ledger_text: str | "ledger_readers.LedgerTexts", fragment=None) -> str:
    """Where a guard looked, for the refusal text.

    A refusal that says "missing `ФАКТ (GREEN):`" without saying which files were scanned sends the
    agent to edit the wrong one — the one new requirement the split adds to every refusal.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        fragment: The single fragment scanned, when the guard narrowed its scope.

    Returns:
        A file name, or a description of the set that was read.
    """
    if fragment is not None:
        return fragment.label
    if isinstance(ledger_text, ledger_readers.LedgerTexts):
        return " and ".join(item.label for item in ledger_text.texts())
    return "the ledger"


def guard_reproduced(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``REPRODUCED`` 1→2: a red test, a baseline, and a clarified task.

    Clarification is a precondition rather than advice because a task understood
    wrongly produces a working solution to a different task. The gate cannot judge
    the answers, but it can require that the asking happened.

    Args:
        ledger_text: Full ledger contents.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming the first missing marker, or ``None``.
    """
    del state
    where = _label(ledger_text)
    if count_markers(_RED_TEST_RE, ledger_text) == 0:
        return Refusal(
            f"cannot enter Phase 2: no failing test in {where}. Phase-1 results are part 2 of the "
            "main task, so the line belongs there. Write the RED test, run it, and record it on a "
            "line starting `FAILING TEST:` with the command and the observed failure."
        )
    if count_markers(_BASELINE_RE, ledger_text) == 0:
        return Refusal(
            f"cannot enter Phase 2: no baseline in {where}. Run the full suite before any change "
            "and record it on a line starting `BASELINE:`, listing what was already failing so a "
            "regression can be told from an old defect."
        )
    if count_markers(_ASSUMPTION_RE, ledger_text) > 0:
        return None
    pairs = count_markers(_CLARIFICATION_Q_RE, ledger_text)
    if 3 <= pairs <= 7:
        return None
    if 1 <= pairs <= 2 and count_markers(_CLARIFICATION_GAP_RE, ledger_text) > 0:
        return None
    return Refusal(
        f"cannot enter Phase 2: task not clarified in {where}. Ask 3-7 questions in Phase 0 and "
        "record them as `Q:`/`A:` pairs under `## Clarifications`. With fewer than three answers, "
        f"name what is still unclear on a `Clarification gap:` line (found {pairs} pair(s), "
        "no gap line). Headless runs write `Assumption:` lines instead."
    )


def guard_already_tried(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``ALREADY_TRIED`` 2→3: a paid attempt exists and nothing is confirmed.

    Phase 2 no longer probes, so "the obvious version failed" cannot be observed;
    the observable equivalent is an attempt already on the record. History has
    priority over a fresh guess, which is why this edge is tested before
    ``FIRST_GUESS``.

    Args:
        ledger_text: Full ledger contents.
        state: Sidecar mapping (unused).

    Returns:
        A refusal when there is no prior attempt, or the task is already solved.
    """
    del state
    attempts = attempt_count(ledger_text)
    if attempts < 0:
        return Refusal(
            "cannot enter research: the ledger has a `Counter reset:` line without the "
            "operator's authorization. Only the operator resets `A`, in the form "
            "`Counter reset: A -> 0 (by operator: <reason>)`."
        )
    if attempts == 0:
        return Refusal(
            "no previous attempt, so Phase 2 must create `H0` and go to Phase 4 "
            "(`FIRST_GUESS`). Research is for the case where the cheap guess is already "
            "spent; it has not been."
        )
    if verdict_of_last_probe(ledger_text) == "CONFIRMED":
        return Refusal(
            "the last probe is already CONFIRMED, so the task is solved. Go to Phase 5 "
            "(`PROVEN`) instead of researching a closed cause."
        )
    return None


def guard_first_guess(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``FIRST_GUESS`` 2→4: exactly one obvious hypothesis, already active.

    In a split run `H0` and the `F2` it proposes live in the subtask file, and `Working on:` is the
    marker of the file the main task's table names — not of whichever file happens to carry one.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming what is missing, or ``None``.
    """
    del state
    headings = ledger_readers.count_hypotheses(ledger_text)
    if headings != 1:
        return Refusal(
            f"Phase 2 creates exactly one `### H0`, found {headings}. Phase 2 makes one "
            "obvious guess; more than one is research (Phase 3), none is no progress."
        )
    hypothesis = ledger_readers.parse_hypotheses(ledger_text).get("H0")
    if hypothesis is None:
        return Refusal("Phase 2 must create `### H0 — <one-line assertion>`.")
    missing = [
        field
        for field, value in (
            ("Rank", hypothesis.rank),
            ("Proposed", hypothesis.proposed),
            ("Origin", hypothesis.origin),
            ("Mechanism", hypothesis.mechanism),
            ("Prediction", hypothesis.prediction),
        )
        if not value
    ]
    if missing:
        return Refusal(
            "`H0` is incomplete, missing: "
            + ", ".join(missing)
            + ". A hypothesis without Mechanism and Prediction cannot be tested; without "
            "Proposed it is not connected to the history."
        )
    records = {record.id for record in ledger_readers.parse_records(ledger_text)}
    if hypothesis.proposed not in records:
        return Refusal(
            f"`H0` says `Proposed | {hypothesis.proposed}`, but there is no such `### F<n>` "
            "block. Phase 2 writes a `Kind: route` record and points the hypothesis at it."
        )
    if attempt_count(ledger_text) > 0:
        return Refusal(
            "the task already has a paid attempt, so this is `ALREADY_TRIED` (2→3), not a "
            "first guess. Do not re-probe the obvious version."
        )
    if active_hypothesis_id(ledger_text) != "H0":
        found = active_hypothesis_id(ledger_text)
        if found == "!":
            return Refusal(
                "no subtask row is open, so no subtask file can carry `Working on: H0`. Mark the "
                "one you are working on `⬜` in the main task's subtask table (§5.3a); every row "
                "closed means the task is finished, not that a guess is waiting."
            )
        return Refusal(
            f"no active hypothesis in {_label(ledger_text)}: write `Working on: H0` when creating "
            "it, in the sub-file of the open subtask. Phase 4 needs the marker to know which "
            "hypothesis an edit belongs to."
        )
    return None


def guard_hypothesis_ready(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``HYPOTHESIS_READY`` 3→4: an unchecked hypothesis is waiting and named.

    ``H0`` has already been probed by the time research runs, so the threshold is
    one *new* unchecked hypothesis, not two inside the phase.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming what is missing, or ``None``.
    """
    del state
    if count_markers(_MERGE_RE, ledger_text) == 0:
        return Refusal(
            f"Phase 3 must record that merging was checked, on a `Merge:` line in the active "
            "subtask file — `Merge: H2 ← H3 — same prediction` or `Merge: none — <why the "
            f"predictions differ>`. Not found in {_label(ledger_text)}; without it, duplicated "
            "hypotheses get probed twice."
        )
    unchecked = ledger_readers.unchecked_hypotheses(ledger_text)
    if not unchecked:
        return Refusal(
            "no unchecked hypothesis: research produced none. Produce at least one "
            "`### H<n>` with Rank, Mechanism and Prediction before entering Phase 4."
        )
    if ledger_readers.count_hypotheses(ledger_text) < 2:
        return Refusal(
            "a single hypothesis in the whole task means research added nothing: `H0` was "
            "already probed. Write the new hypothesis as `### H<n>`."
        )
    active = active_hypothesis_id(ledger_text)
    if active == "?":
        return Refusal(
            "the active subtask file has more than one `Working on:` line. Rewrite the single "
            "marker instead of appending another, so an edit cannot be attributed to the wrong "
            "hypothesis."
        )
    if active == "!":
        return Refusal(
            "no subtask row is open, so no subtask file can carry `Working on:`. Mark the one you "
            "are working on `⬜` in the main task's subtask table (§5.3a); every row closed means "
            "the task is finished, not that a hypothesis is waiting."
        )
    if not active:
        return Refusal(
            f"no active hypothesis in {_label(ledger_text)}: name the one to probe on a "
            "`Working on: H<n>` line in the subtask file, picked by Rank (or the same `H` you just "
            "deepened)."
        )
    if active not in {hypothesis.id for hypothesis in unchecked}:
        return Refusal(
            f"`Working on: {active}` is not an unchecked hypothesis. Name one that still "
            "needs a probe, by `Rank`."
        )
    # CR-45: Discriminator is required once two hypotheses exist — without it a probe cannot
    # separate this claim from its neighbour (templates/hypothesis-block.md).
    if ledger_readers.count_hypotheses(ledger_text) >= 2:
        missing = [
            hypothesis.id
            for hypothesis in ledger_readers.parse_hypotheses(ledger_text).values()
            if not str(hypothesis.discriminator or "").strip()
        ]
        if missing:
            listed = ", ".join(missing)
            return Refusal(
                f"`Discriminator` is required when there are two or more hypotheses; missing on "
                f"{listed}. Write how a probe would separate each claim from its neighbour."
            )
    return None


def _skipped_without_goal(ledger_text: str | "ledger_readers.LedgerTexts") -> str:
    """Refuse ``SKIPPED`` that stands in for an unfinished probe (§5.1).

    A skipped hypothesis is legitimate only when another one reached ``CONFIRMED`` and the
    defect is closed — then a further probe is work without a target. Without that, ``SKIPPED``
    means "declined to check", and accepting it would turn the queue into a formality: eleven
    hypotheses, none probed, all marked skipped, run declared ``DONE``.

    Reading the last probe is not enough here: ``PROVEN`` already requires it to be
    ``CONFIRMED``, so that check would always pass. What matters is whether **any** hypothesis
    other than the skipped ones was confirmed, and the skip lines themselves.

    Args:
        ledger_text: Full ledger contents.

    Returns:
        A refusal naming the first problem, or an empty string when every skip is justified.
    """
    parsed = ledger_readers.parse_hypotheses(ledger_text).values()
    skipped = [hypothesis for hypothesis in parsed if hypothesis.status == "SKIPPED"]
    if not skipped:
        return ""
    confirmed = [
        hypothesis.id
        for hypothesis in ledger_readers.parse_hypotheses(ledger_text).values()
        if hypothesis.status == "CONFIRMED"
    ]
    if not confirmed:
        return (
            f"{', '.join(hypothesis.id for hypothesis in skipped)} marked `SKIPPED`, but no "
            "hypothesis reached `CONFIRMED`. A skip is allowed only when the goal is already "
            "met by another hypothesis; without one it means the probe was declined, not that "
            "it was unnecessary. Probe the highest-ranked hypothesis, or record `REFUTED` if "
            "it is wrong."
        )
    reasonless = [
        hypothesis.id
        for hypothesis in skipped
        if not hypothesis.records[-1].reason.strip()
    ]
    if reasonless:
        return (
            f"{', '.join(reasonless)} marked `SKIPPED` without a reason. Write "
            "`- F<n> → SKIPPED — <what made it unnecessary>`; an unexplained skip reads as "
            "an omission, and the next session cannot tell the two apart."
        )
    return ""


def guard_proven(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``PROVEN`` 4→5: the verdict is backed by evidence mirrored per verdict type.

    The queue is deliberately not checked here: a ``CONFIRMED`` hypothesis closes the defect,
    and probing the rest afterwards is work without a target (§5.1). What **is** checked is
    that a skipped hypothesis was not a way of avoiding work: ``SKIPPED`` is allowed only when
    some hypothesis reached ``CONFIRMED``, which in this edge is the probe's own scope.

    Args:
        ledger_text: Full ledger contents.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming the first missing proof, or ``None``.
    """
    del state
    verdict = verdict_of_last_probe(ledger_text)
    if verdict == "PARTIALLY":
        return Refusal(
            "`PARTIALLY CONFIRMED` is not a proof: it returns to Phase 3 by `DEEPEN_SAME`, "
            "not to Phase 5."
        )
    if verdict != "CONFIRMED":
        return Refusal(
            "cannot enter Phase 5: the last probe has no CONFIRMED verdict. Phase 5 only "
            "checks that something worked."
        )
    if isinstance(ledger_text, ledger_readers.LedgerTexts) and ledger_text.is_split:
        open_siblings = [
            row
            for row in ledger_readers.parse_subtasks(ledger_text.main.text)
            if row.id != ledger_text.active and not row.closed
        ]
        if open_siblings:
            ids = ", ".join(row.id for row in open_siblings)
            return Refusal(
                f"cannot enter Phase 5: open sibling subtask(s) remain: {ids}. "
                "Finish or explicitly skip every sibling before completing the parent task."
            )
    skipped_problem = _skipped_without_goal(ledger_text)
    if skipped_problem:
        return Refusal(skipped_problem)
    probe = last_probe(ledger_text)
    assert probe is not None
    if isinstance(ledger_text, ledger_readers.LedgerTexts) and ledger_text.is_split:
        active = ledger_text.active_fragment()
        if active is not None and probe.source and probe.source != active.label:
            return Refusal(
                f"cannot enter Phase 5: the last probe ({probe.id}) is in {probe.source}, and this "
                f"run works on {active.label} ({ledger_text.active}). A verdict reached in another "
                "subtask does not prove this one — probe it here, or finish it and move the table "
                "marker first (§5.3a)."
            )
    where = probe.source or _label(ledger_text)
    if count_markers(_ATTEMPT_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: no `Attempt <k> consumed` line in {where}, so the production "
            "code was never changed (step 4.6). A fixed test is not a fixed bug."
        )
    if count_markers(_RED_FACT_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: no `ФАКТ (RED):` in {where} — nothing proves the target tests "
            "failed before the change."
        )
    if count_markers(_LOGS_FACT_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: no `ФАКТ (логи):` in {where}. Without logs the cycle says the "
            "fix worked but not why, and the next defect of the same class repeats."
        )
    if count_markers(_BUG_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: the bug nature is not named in {where}. Write `Bug: stable` or "
            "`Bug: flaky`; a flake and a bug are proved differently."
        )
    if count_markers(_GREEN_FACT_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: no `ФАКТ (GREEN):` in {where} — the full suite after the "
            "change is not recorded."
        )
    if count_markers(_SECRETS_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: no `Secrets scan:` line in {where}. Step 4.6a was skipped, and "
            "the gate cannot see the diff you wrote."
        )
    if not results_table_present(probe.body):
        return Refusal(
            f"cannot enter Phase 5: no results table with the `До`, `После`, `Порог`, `Вывод` "
            f"columns in {where} (§11). 'It works' without before and after cannot be checked."
        )
    target_tests = count_markers(_RED_TEST_RE, probe.body)
    if target_tests < 2 and count_markers(_CORNER_RE, probe.body) == 0:
        return Refusal(
            f"cannot enter Phase 5: one target test in {where} is not a boundary. Add a second test "
            "or record `Corner cases: none — <why this behaviour has no edges>`."
        )
    return None


def guard_next_in_queue(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``NEXT_IN_QUEUE`` 4→4: refuted, and the next hypothesis is already named.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming the first missing proof, or ``None``.
    """
    del state
    attempts = attempt_count(ledger_text)
    if attempts < 0:
        return Refusal("the ledger has an unauthorized `Counter reset:` line.")
    if attempts >= ledger_readers.MAX_ATTEMPTS:
        return Refusal(
            f"attempt cap reached ({attempts} of {ledger_readers.MAX_ATTEMPTS}): write "
            "`STATUS: LIMIT_REACHED` with `## Report` (step 4.10)."
        )
    if verdict_of_last_probe(ledger_text) != "REFUTED":
        return Refusal(
            "`NEXT_IN_QUEUE` requires a REFUTED verdict. A partial hit is deepened by "
            "`DEEPEN_SAME`; a confirmed one goes to `PROVEN`."
        )
    probe = last_probe(ledger_text)
    assert probe is not None
    if count_markers(_LOGS_FACT_RE, probe.body) == 0:
        return Refusal(
            "refutation without `ФАКТ (логи):` is not a verdict: a silent test does not "
            "prove the mechanism is absent. Show in the logs that it is not there."
        )
    if count_markers(_REVERT_RE, probe.body) == 0:
        return Refusal(
            "a refuted probe must be rolled back before moving on: record `Revert:` with "
            "the files you restored (step 4.8)."
        )
    current_rank = _rank_of(ledger_text, probe.scope)
    waiting = [
        hypothesis
        for hypothesis in ledger_readers.unchecked_hypotheses(ledger_text)
        if hypothesis.rank > current_rank and hypothesis.id != probe.scope
    ]
    if not waiting:
        return Refusal(
            "the queue is empty, so the next step is `QUEUE_EXHAUSTED`: return to Phase 3 "
            "with `NEW INFORMATION:` and look for new hypotheses."
        )
    next_hypothesis = waiting[0]
    active = active_hypothesis_id(ledger_text)
    if active != next_hypothesis.id:
        return Refusal(
            "switch `Working on:` to the next hypothesis before this edge: expected "
            f"`Working on: {next_hypothesis.id}` (Rank {next_hypothesis.rank}), found "
            f"`{active or 'nothing'}`. Step 4.9a does that; step 4.0 only confirms it."
        )
    return None


def guard_queue_exhausted(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``QUEUE_EXHAUSTED`` 4→3: refuted with nothing left to probe.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming what is missing, or ``None``.
    """
    del state
    attempts = attempt_count(ledger_text)
    if attempts < 0:
        return Refusal("the ledger has an unauthorized `Counter reset:` line.")
    if attempts >= ledger_readers.MAX_ATTEMPTS:
        return Refusal(
            f"attempt cap reached ({attempts} of {ledger_readers.MAX_ATTEMPTS}): write "
            "`STATUS: LIMIT_REACHED` with `## Report` (step 4.10)."
        )
    if verdict_of_last_probe(ledger_text) != "REFUTED":
        return Refusal(
            "`QUEUE_EXHAUSTED` requires a REFUTED verdict; a partial hit goes back by "
            "`DEEPEN_SAME`."
        )
    probe = last_probe(ledger_text)
    assert probe is not None
    if count_markers(_LOGS_FACT_RE, probe.body) == 0:
        return Refusal("refutation without `ФАКТ (логи):` is not a verdict.")
    if count_markers(_REVERT_RE, probe.body) == 0:
        return Refusal("a refuted probe must be rolled back: record `Revert:` (step 4.8).")
    if ledger_readers.unchecked_hypotheses(ledger_text):
        return Refusal(
            "queue not empty: an unchecked hypothesis is already paid for. Use "
            "`NEXT_IN_QUEUE` instead of researching a case you have already formulated."
        )
    if count_markers(_NEW_INFO_RE, probe.body) == 0:
        return Refusal(
            "returning to research needs `NEW INFORMATION:` — what this cycle taught that "
            "makes a new hypothesis possible. A return that teaches nothing repeats the "
            "same round."
        )
    return None


def guard_deepen_same(ledger_text: str | "ledger_readers.LedgerTexts", state: dict[str, Any]) -> Refusal | None:
    """``DEEPEN_SAME`` 4→3: partially right, so the same hypothesis is deepened.

    The queue is irrelevant here: a partial hit is deepened, not abandoned for the
    next hypothesis and not returned to research as if it had failed.

    Args:
        ledger_text: Ledger contents, or the main task plus its sub-files.
        state: Sidecar mapping (unused).

    Returns:
        A refusal naming what is missing, or ``None``.
    """
    del state
    attempts = attempt_count(ledger_text)
    if attempts < 0:
        return Refusal("the ledger has an unauthorized `Counter reset:` line.")
    if attempts >= ledger_readers.MAX_ATTEMPTS:
        return Refusal(
            f"attempt cap reached ({attempts} of {ledger_readers.MAX_ATTEMPTS}): write "
            "`STATUS: LIMIT_REACHED` with `## Report` (step 4.10)."
        )
    if verdict_of_last_probe(ledger_text) != "PARTIALLY":
        return Refusal(
            "`DEEPEN_SAME` requires `PARTIALLY CONFIRMED`. A refuted hypothesis is dead "
            "(`NEXT_IN_QUEUE` or `QUEUE_EXHAUSTED`); a confirmed one goes to `PROVEN`."
        )
    probe = last_probe(ledger_text)
    assert probe is not None
    has_delta = count_markers(_DELTA_RE, probe.body) > 0
    has_regression = count_markers(_REGRESSION_RE, probe.body) > 0
    has_revert = count_markers(_REVERT_RE, probe.body) > 0
    if not has_delta and not has_regression:
        return Refusal(
            "progress needs evidence: either `ФАКТ (дельта):` with three numbers (baseline, "
            "after, expected) or `ФАКТ (регрессия): <named test>`. Unchanged numbers are "
            "`REFUTED`, not partial progress."
        )
    if has_delta:
        delta = _DELTA_RE.search(probe.body)
        assert delta is not None
        line = probe.body[delta.end() :].splitlines()[0] if probe.body[delta.end() :] else ""
        numbers = _NUMBER_RE.findall(line)
        if len(numbers) < 3:
            return Refusal(
                "`ФАКТ (дельта):` needs three numbers on that line — baseline, after, and "
                f"expected — found {len(numbers)}."
            )
        if has_revert:
            return Refusal(
                "`Revert:` is forbidden when a delta exists: the numbers moved, so the "
                "probe bought understanding. Rolling it back throws that away."
            )
    if not has_delta and not has_revert:
        return Refusal(
            "case C (regression without progress) must be rolled back: record `Revert:` "
            "with the files you restored."
        )
    if count_markers(_LOGS_FACT_RE, probe.body) == 0:
        return Refusal("a verdict without `ФАКТ (логи):` is not supported by evidence.")
    if count_markers(_NEW_INFO_RE, probe.body) == 0:
        return Refusal(
            "deepening the same hypothesis needs `NEW INFORMATION:` — what the probe added "
            "to `Mechanism` or `Prediction`."
        )
    if has_delta and has_regression and count_markers(_RESOLUTION_RE, probe.body) == 0:
        return Refusal(
            "metrics moved in opposite directions: name the criterion you prioritised on a "
            "`Resolution:` line (step 4.7a). The gate checks presence; a human checks the "
            "reasoning."
        )
    if active_hypothesis_id(ledger_text) != probe.scope:
        return Refusal(
            f"`DEEPEN_SAME` deepens the same hypothesis: keep `Working on: {probe.scope}` in the "
            f"active subtask file, found `{active_hypothesis_id(ledger_text) or 'nothing'}`."
        )
    return None


# --- edges -------------------------------------------------------------------


@dataclass(frozen=True)
class Edge:
    """One named transition between phases.

    The name is the key because the phase pair is not unique: ``QUEUE_EXHAUSTED``
    and ``DEEPEN_SAME`` both lead ``4→3`` for different reasons, with different
    verdicts and different proofs.

    Attributes:
        name: Why the transition happens, e.g. ``"QUEUE_EXHAUSTED"``.
        from_phase: Phase left.
        to_phase: Phase entered.
        guard: Precondition read from the ledger.
    """

    name: str
    from_phase: int
    to_phase: int
    guard: Callable[[str, dict[str, Any]], Refusal | None]


EDGES: Final[tuple[Edge, ...]] = (
    Edge("REPRODUCED", 1, 2, guard_reproduced),
    Edge("ALREADY_TRIED", 2, 3, guard_already_tried),
    Edge("FIRST_GUESS", 2, 4, guard_first_guess),
    Edge("HYPOTHESIS_READY", 3, 4, guard_hypothesis_ready),
    Edge("PROVEN", 4, 5, guard_proven),
    Edge("NEXT_IN_QUEUE", 4, 4, guard_next_in_queue),
    Edge("QUEUE_EXHAUSTED", 4, 3, guard_queue_exhausted),
    Edge("DEEPEN_SAME", 4, 3, guard_deepen_same),
)

#: Edge lookup by name. A phase-pair key could not hold both ``4→3`` edges.
EDGES_BY_NAME: Final[dict[str, Edge]] = {edge.name: edge for edge in EDGES}


def edges_between(current: int, target: int) -> list[Edge]:
    """Edges leading from ``current`` to ``target``.

    Args:
        current: Current phase.
        target: Requested phase.

    Returns:
        Matching edges, in declaration order.
    """
    return [edge for edge in EDGES if (edge.from_phase, edge.to_phase) == (current, target)]


def phase_gate_enabled(ledger_text: str) -> bool:
    """Whether the Phase-1 write ban applies to this ledger.

    Args:
        ledger_text: Full ledger contents.

    Returns:
        ``False`` only when the ledger opts out with a `Phase gate: off` line.
    """
    return _PHASE_GATE_OFF_RE.search(ledger_text) is None


def _load_mirror_module():
    """Import ``bugfixer.mirror`` with plugin ``lib/`` on ``sys.path`` when needed."""
    try:
        from bugfixer import mirror as mirror_module
    except ImportError:
        lib = Path(__file__).resolve().parents[1] / "lib"
        if str(lib) not in sys.path:
            sys.path.insert(0, str(lib))
        from bugfixer import mirror as mirror_module
    return mirror_module


def _mirror_hash_refusal(
    *,
    code: int,
    user_file: Path,
    task_id: str,
    mirror_module: object,
) -> str | None:
    """Refusal text for a non-OK ``check_mirror`` exit, or ``None`` when exit is OK."""
    if code == mirror_module.EXIT_OK:  # type: ignore[attr-defined]
        return None
    quote = (
        'Rule (invariant 57): "After mirror, the run\'s ledger is under `.dg_bug_fixer`."\n'
        f"Fix: `bugfixer mirror --check {user_file}` then re-sync / re-mirror before "
        "`advance 3`."
    )
    if code == mirror_module.EXIT_CHANGED:  # type: ignore[attr-defined]
        return (
            f"the user task changed since the mirror was built (`bugfixer mirror --check` "
            f"exit {code}). Rule (TASK-091 ST-3 / TASK-092): re-read the user file once, sync "
            f"the mirror under `.dg_bug_fixer/tasks/{task_id}/`, then re-run `bugfixer mirror` "
            f"before generating hypotheses in phase 3.\n{quote}"
        )
    if code == mirror_module.EXIT_GONE:  # type: ignore[attr-defined]
        return (
            f"the user task file is gone; cannot enter phase 3 without it "
            f"(`bugfixer mirror --check` exit {code}).\n{quote}"
        )
    return (
        f"no mirror hash for {user_file}: run `bugfixer mirror {user_file}` in phase 1 "
        f"before advancing to phase 3 (TASK-091 ST-3).\n{quote}"
    )


def _mirror_transition_problem(ledger: Path, current: int, target: int) -> str | None:
    """TASK-091 ST-3 / TASK-092: mirror before leaving phase 1; hash-check at 2→3.

    When ``ledger`` is already the mirror ``main.md``, 2→3 still re-checks ``.source.json``
    against the recorded user path (review F2). Tooling ledgers (``Phase gate: off``) skip.
    A missing mirror at 1→2 on a user ledger with broken File links is refused.

    Args:
        ledger: Active ledger path.
        current: Phase before the transition.
        target: Requested phase.

    Returns:
        Refusal text, or ``None`` when the transition may proceed.
    """
    mirror_module = _load_mirror_module()

    # Documented workflow: advances use mirror main.md — hash check must still run (F2).
    if ".dg_bug_fixer" in ledger.parts and ledger.name == "main.md":
        if current == 2 and target == 3:
            source = ledger.parent / ".source.json"
            if not source.is_file():
                return (
                    f"no `.source.json` beside {ledger}: run `bugfixer mirror` in phase 1 "
                    "before advancing to phase 3 (TASK-091 ST-3).\n"
                    'Rule (invariant 57): "After mirror, the run\'s ledger is under '
                    '`.dg_bug_fixer`."\n'
                    "Fix: `bugfixer mirror <user-task-file>` then retry `advance 3`."
                )
            try:
                recorded = json.loads(source.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return (
                    f"unreadable `.source.json` beside {ledger}; re-run `bugfixer mirror`."
                )
            user_file = Path(str(recorded.get("path") or "")).expanduser()
            task_id = str(recorded.get("task_id") or mirror_module.task_id_of(ledger))
            if not user_file.as_posix():
                return f"`.source.json` beside {ledger} has no path; re-run `bugfixer mirror`."
            code = mirror_module.check_mirror(user_file)
            return _mirror_hash_refusal(
                code=code,
                user_file=user_file,
                task_id=task_id,
                mirror_module=mirror_module,
            )
        return None

    try:
        text = ledger.read_text(encoding="utf-8")
    except OSError:
        return None
    if not phase_gate_enabled(text):
        return None
    # TASK-090 shape: ST- rows whose File links do not resolve. Ledgers that already
    # have tasks/TASK-n/ST-k.md on disk are already split — no mirror required.
    rows = re.findall(
        r"^\|\s*(ST-[\w.]+)\s*\|[^|]*\|\s*\[[^\]]*\]\(([^)]+)\)",
        text,
        re.MULTILINE,
    )
    if not rows:
        return None
    broken = [
        link
        for _st_id, link in rows
        if not (ledger.parent / link).is_file()
    ]
    if not broken:
        return None

    task_id = mirror_module.task_id_of(ledger)
    root = mirror_module.mirror_root(mirror_module._project_of(ledger), task_id)
    if current == 1 and target == 2:
        if not (root / "main.md").is_file():
            return (
                f"phase 1 must mirror the user task first: `bugfixer mirror {ledger}`. "
                "Rule (TASK-091 ST-3 / invariant 57): an existing ledger is copied into "
                f"`.dg_bug_fixer/tasks/{task_id}/` and the user's file is never rewritten. "
                f"Broken links: {', '.join(broken[:5])}. Missing: {root / 'main.md'}.\n"
                'Rule (invariant 57): "After mirror, the run\'s ledger is under '
                '`.dg_bug_fixer`."\n'
                f"Fix: `bugfixer mirror {ledger}` then `bugfixer state "
                f"{root / 'main.md'} advance 2 …`."
            )
        return None
    if current == 2 and target == 3:
        if not (root / ".source.json").is_file():
            return None
        code = mirror_module.check_mirror(ledger)
        return _mirror_hash_refusal(
            code=code,
            user_file=ledger,
            task_id=task_id,
            mirror_module=mirror_module,
        )
    return None


def advance(
    ledger: Path,
    target: int,
    *,
    evidence: str,
    edge: str | None = None,
) -> tuple[dict[str, Any] | None, Refusal | None]:
    """Move the ledger to ``target`` phase if the named edge is legal and proven.

    Args:
        ledger: Ledger file.
        target: Destination phase.
        evidence: Why the transition is justified; stored in history verbatim.
        edge: Edge name. Required when several edges share the phase pair — guessing
            would be exactly the silent substitution the skill forbids.

    Returns:
        ``(state, None)`` on success, or ``(None, refusal)`` when refused.
    """
    state = load(ledger)
    current = int(state.get("phase") or 1)

    if target not in VALID_PHASES:
        return None, Refusal(f"phase must be one of {VALID_PHASES}, got {target}.")

    if target == current and edge is None:
        # Re-setting the current phase is a no-op; only a named same-phase edge
        # (NEXT_IN_QUEUE) is a real transition and must be proved.
        return state, None

    candidates = edges_between(current, target)
    if not candidates:
        allowed = ", ".join(f"{item.name}({item.from_phase}->{item.to_phase})" for item in EDGES)
        return None, Refusal(
            f"illegal transition {current}->{target}. Named edges: {allowed}. "
            "Skipping a phase is the defect this guard exists to prevent."
        )

    chosen: Edge
    if edge is not None:
        matched = next((item for item in candidates if item.name == edge), None)
        if matched is None:
            names = ", ".join(item.name for item in candidates)
            return None, Refusal(
                f"edge {edge} does not lead {current}->{target}. Allowed here: {names}."
            )
        chosen = matched
    elif len(candidates) > 1:
        names = ", ".join(item.name for item in candidates)
        return None, Refusal(
            f"{current}->{target} has more than one meaning: {names}. Name the edge with "
            "`--edge`; they differ in verdict, proof and what happens next."
        )
    else:
        chosen = candidates[0]

    if not evidence.strip():
        return None, Refusal(
            f"transition {chosen.name} needs --evidence: one line saying what justified "
            "the move, stored in the journal."
        )

    ledger_text = ledger_readers.ledger_texts(ledger)
    for problem in ledger_readers.counter_problems(ledger_text):
        return None, Refusal(problem)
    for problem in ledger_readers.numbering_problems(ledger_text):
        return None, Refusal(problem)
    refusal = chosen.guard(ledger_text, state)
    if refusal is not None:
        return None, refusal

    mirror_problem = _mirror_transition_problem(ledger, current, target)
    if mirror_problem is not None:
        return None, Refusal(mirror_problem)

    # Invariant 32: one record per event, appended. The reason goes into ``why`` so a
    # reader of the journal sees the same justification the agent wrote.
    #
    # The subtask is recorded too, and not for the log's sake: the decomposition prompt asks whether this
    # run has gone into the same subtask five times, and that count has no other source. A transition that
    # does not say which subtask it was made for cannot answer it.
    _journal.append_event(
        ledger,
        event="advance",
        why=evidence.strip(),
        **{
            "from": current,
            "to": target,
            "edge": chosen.name,
            "subtask": ledger_text.active or None,
        },
    )
    updated = load(ledger)
    return updated, None


def _require_ledger(raw: str) -> Path:
    """Validate the ledger path argument.

    Args:
        raw: Path from argv.

    Returns:
        Existing ledger path.

    Raises:
        SystemExit: If the ledger does not exist.
    """
    ledger = Path(raw).expanduser()
    if not ledger.is_file():
        print(f"bugfixer-state: no such ledger: {ledger}", file=sys.stderr)
        raise SystemExit(2)
    return ledger


#: How many times a run may enter the same subtask at phase 3 before decomposition is suggested.
#:
#: The operator's threshold, 2026-11-30 02:04: *"решение когда нужно делать декомпозицию - можно после 5
#: попыток работы над подзадачей (5 раз перешли в подзадачу на фазе 3) предлагать ии агенту перед
#: продолжением выполнить декомпозицию этой подзадачи"*. A suggestion, not a refusal: the run may know
#: better, and a gate that refused here would be a gate deciding how much work a subtask is worth.
DECOMPOSE_AFTER: Final[int] = 5


def _print_route(ledger: Path) -> int:
    """Print the two answers phase 2 needs, and the exit they decide (TASK-089 ST-7, operator 04:39).

    `ALREADY_TRIED` reads exactly two things — the attempt count and the last verdict — and both are computed
    over the whole run here. So phase 2 does not need a sub-file's **text** to route: it needs two numbers, and a
    number is not a read. Printing them is what lets step 2.1 stay on the main task.

    The edge is derived from the same guard the transition runs, so the answer and the transition cannot
    disagree: a verb that decided `ALREADY_TRIED` while `guard_already_tried` refused would send the agent into
    a retry loop.

    Args:
        ledger: The task file.

    Returns:
        ``0`` when the answers were printed, ``2`` when the ledger cannot be routed.
    """
    try:
        _journal.read_events(ledger)
    except _journal.JournalError as error:
        print(f"bugfixer-state: {error}", file=sys.stderr)
        return 2
    text = ledger_readers.ledger_texts(ledger)

    for fragment in text.subfiles:
        if fragment.unreadable:
            print(
                f"bugfixer-state: cannot read the sub-task file {fragment.label} ({fragment.path}), so the "
                "attempt count cannot be trusted: a file that could not be read is not a file with no "
                "attempts. Fix its permissions or remove it from the task folder.",
                file=sys.stderr,
            )
            return 2
    try:
        text.require_active()
    except texts_module.AmbiguousSubtaskError as refusal:
        # Two rows claim to be in work. That is a refusal in **any** ledger: the answer would be about a
        # subtask the table cannot name.
        print(f"bugfixer-state: {refusal}", file=sys.stderr)
        return 2
    except texts_module.NoOpenSubtaskError as refusal:
        # A finished table is a legitimate ledger and routes fine — phases 1-2 do not need an open row.
        # An inline ledger has no table at all, and needs none either. Only a **split** ledger with no
        # open row is answered here, and it routes: the history is what decides the exit.
        del refusal

    attempts = attempt_count(text)
    if attempts < 0:
        print(
            "bugfixer-state: the ledger has a `Counter reset:` line without the operator's authorization, "
            "so no attempt count is printed. Only the operator resets `A`, in the form "
            "`Counter reset: A -> 0 (by operator: <reason>)`.",
            file=sys.stderr,
        )
        return 2

    phase = int(load(ledger).get("phase") or 1)
    verdict = verdict_of_last_probe(text)
    edge = "ALREADY_TRIED" if attempts > 0 and verdict != "CONFIRMED" else ""
    if verdict == "CONFIRMED":
        edge = "PROVEN"
    elif attempts == 0:
        edge = "FIRST_GUESS"
    # CR-28: never propose an edge the current phase cannot take — `advance` would refuse it.
    named = EDGES_BY_NAME.get(edge)
    if named is None or named.from_phase != phase:
        edge = ""

    print(
        json.dumps(
            {
                "attempts": attempts,
                "last_verdict": verdict,
                "edge": edge,
                "active_subtask": text.active,
                "phase": phase,
            },
            indent=2,
        )
    )
    return 0


def _print_subtasks(ledger: Path) -> int:
    """Print the sub-task status table as the gate reads it (§5.3a), with its decomposition parent.

    The table is the only machine-readable place a sub-task's state lives, so an operator
    asking "what is still open" should get the same answer the gate uses — not a fresh reading of
    the sub-files, which the gate never opens for this.

    Args:
        ledger: Ledger file.

    Returns:
        ``0`` when every row is readable, ``2`` when one is not (the reason is printed).
    """
    text = ledger.read_text(encoding="utf-8", errors="replace")
    rows = ledger_readers.parse_subtasks(text)
    if not rows:
        print("bugfixer-state: no sub-task table in this ledger", file=sys.stderr)
        return 2
    try:
        events = _journal.read_events(ledger)
    except _journal.JournalError as error:
        # CR-28: a torn journal is exit 2 with a reason, not an uncaught traceback.
        print(f"bugfixer-state: {error}", file=sys.stderr)
        return 2
    for row in rows:
        state = "closed" if row.closed else "OPEN"
        detail = f" — {row.text}" if row.text else ""
        visits = _journal.entries_into(events, row.id)
        parent = texts_module.parent_of(f"{row.title} {row.text}")
        marks = []
        if parent:
            marks.append(f"for {parent}")
        if visits >= DECOMPOSE_AFTER:
            marks.append(f"{visits} visits — consider decomposing")
        suffix = f"  [{'; '.join(marks)}]" if marks else ""
        print(f"{row.id:8} {row.marker:3} {state:6} {row.title}{detail}{suffix}")
    problems = ledger_readers.subtask_status_problems(text)
    for problem in problems:
        print(f"bugfixer-state: {problem}", file=sys.stderr)
    return 2 if problems else 0


def _set_status(ledger: Path, raw: str) -> int:
    """Record a run status in the journal.

    Terminal statuses are refused while the task still holds a secret: the finish is the statement
    "this is done", and a leak beside it is an unfinished job (invariant 26, §10). Ordinary work
    stays open — the operator's ruling of 2026-11-28 15:02 is that writing a secret is refused,
    not access to a file that holds one — but the run cannot be declared clean.

    Args:
        ledger: Ledger file.
        raw: Status value from argv.

    Returns:
        Process exit code.
    """
    status = raw.upper()
    if status not in VALID_STATUSES:
        print(f"bugfixer-state: status must be one of {VALID_STATUSES}", file=sys.stderr)
        return 2
    # Invariant 54 applies to both writers. This is the second one: the rule enforced on the ledger
    # marker alone left the CLI free to record `DONE` for a run whose journal never moved, which is
    # the same claim made through the door the gate itself opened (measured, ST-23).
    if status in {"DONE", "PARTIAL"}:
        current = int(load(ledger).get("phase") or 1)
        if current < 5:
            print(
                f"bugfixer-state: `STATUS: {status}` is written by phase 5, and this run is in "
                f"phase {current}. The status is the claim that the phases ran; the journal is "
                "the evidence, and it records no transition reaching phase 5. Advance the run "
                "first, or use BLOCKED, which is available from any phase (spec §9, invariant 54).",
                file=sys.stderr,
            )
            return 2
    if status in {"DONE", "PARTIAL", "LIMIT_REACHED", "BLOCKED"}:
        text = ledger.read_text(encoding="utf-8", errors="replace")
        lingering = ledger_readers.secret_problems(ledger, text)
        if lingering:
            print(
                "bugfixer-state: the task still holds a secret, so the run cannot be declared "
                f"finished: {lingering[0]} Remove it first — the status would record a finished "
                "run beside an unresolved leak (spec §10, invariant 26).",
                file=sys.stderr,
            )
            return 2
    _journal.append_event(
        ledger, event="status", why="status recorded by the state CLI", status=status
    )
    print(json.dumps(load(ledger), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code: ``0`` success, ``2`` refused or invalid input.
    """
    parser = argparse.ArgumentParser(
        prog="bugfixer_gate_state.py",
        description="Read or advance the phase state machine for a bug-fixer ledger.",
    )
    parser.add_argument("ledger", help="ledger file (the task file for the bug)")
    parser.add_argument(
        "field",
        nargs="?",
        choices=("phase", "advance", "status", "edges", "subtasks", "route", "cost"),
    )
    parser.add_argument("value", nargs="?", help="target phase, or status value")
    parser.add_argument(
        "--evidence",
        default="",
        help="what justified this transition; stored verbatim in history",
    )
    parser.add_argument(
        "--edge",
        default=None,
        help="edge name; required when several edges share the phase pair",
    )
    args = parser.parse_args(argv)

    ledger = _require_ledger(args.ledger)

    if args.field is None:
        print(json.dumps(load(ledger), indent=2))
        return 0

    if args.field == "edges":
        for item in EDGES:
            print(f"{item.name}\t{item.from_phase}->{item.to_phase}")
        return 0

    if args.field == "subtasks":
        return _print_subtasks(ledger)

    if args.field == "route":
        return _print_route(ledger)

    if args.field == "cost":
        # TASK-091 ST-5: measure and report only — never refuse on a count.
        events = _journal.read_events(ledger)
        denies = [row for row in events if row.get("event") == "deny"]
        by_rule: dict[str, int] = {}
        for row in denies:
            key = str(row.get("verdict_of") or "unknown")
            by_rule[key] = by_rule.get(key, 0) + 1
        report = {
            "calls_recorded": len(events),
            "denies": len(denies),
            "denies_by_rule": by_rule,
            "advances": sum(1 for row in events if row.get("event") == "advance"),
            "phase": load(ledger).get("phase"),
            "note": "counters only — no consumption ceiling (TASK-091 ST-5)",
        }
        print(json.dumps(report, indent=2))
        return 0

    if args.value is None:
        print(f"bugfixer-state: {args.field} requires a value", file=sys.stderr)
        return 2

    if args.field == "status":
        return _set_status(ledger, args.value)

    try:
        target = int(args.value)
    except ValueError:
        print(f"bugfixer-state: phase must be one of {VALID_PHASES}", file=sys.stderr)
        return 2

    state, refusal = advance(ledger, target, evidence=args.evidence, edge=args.edge)
    if refusal is not None:
        print(f"bugfixer-state: {refusal.reason}", file=sys.stderr)
        return 2
    print(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
