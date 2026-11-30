"""Every text one run's records may live in (TASK-089 ST-5, spec §5.3a).

A subtask is a file. The main task holds four parts — the description, the phase-1 results, the
subtask list, the report — and everything done on a subtask lives in
``tasks/TASK-<n>/ST-<k>.md``. The readers were written when a ledger was one text, so every one of
them that looks for ``### H<n>`` or ``### F<n>`` must be given the *set* of texts now.

Two decisions this module makes, both measured rather than assumed:

**Records come from `ST-*.md` only.** The secret scan walks the whole task folder to depth 2, and
that is right for a secret: it must be found wherever it was written. A record number is the
opposite — it has to mean one thing. Measured over ``tasks/TASK-086/``: the heading ``### F1 —``
exists in ``findings/journal.md`` *and* in ``ST-24-orchestrator-five-phases.md``, and
``handoff-*.md`` carries descriptive ``### F2 —``/``### F4 —`` headings. A reader scoped like the
secret scan would read three different ``F1``s as one record.

**Order is the order work happened in, not the alphabet.** Fragments are ordered main first, then
sub-files in the order the main task's subtask table lists them, then anything the table does not
name, sorted. ``ФАКТ (GREEN):`` and ``ФАКТ (регрессия):`` are compared by position, so an order that
came from file names would decide which run is "last" by spelling.

**An inline ledger is not a special case.** A ``str`` handed to a reader becomes one anonymous
fragment, so a ledger with no sub-files is parsed by the same code as a split one and the 133
existing ledgers keep working with no migration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

#: How deep a sub-task may nest — **one level, and that is a rule, not a limit**.
#:
#: A subtask exists to divide one task's work, and a subtask of a subtask divides a division: the run then
#: has two lists to keep in step, and reading a phase costs the whole path down to a leaf. Measured on the
#: alternative: the saving comes from reading one file instead of many, and a nested tree restores the many.
#: Decomposition is **flat** — every subtask is a file of the main task, marked with the subtask it was
#: created to break down. See :data:`_PARENT_SUFFIX`.
MAX_DEPTH: Final[int] = 1

#: The marker that says which subtask a subtask was created for: `ST-7 (for ST-3)`.
#:
#: The operator's decision of 2026-11-30 02:04: decomposition goes flat, never nested, because a subtask
#: is always created inside the solution of the main task. The parent is a **label on a row of the main
#: task's table**, not a directory, so the reader still opens one file and the table still lists every
#: subtask in one place.
_PARENT_PATTERN: Final[str] = r"\(for\s+(ST-[\w.]+)\)"

#: ``ST-<k>`` from a sub-task file name: ``ST-7.md`` and ``ST-7-journal.md`` are both ``ST-7``.
_SUBTASK_ID_RE: Final[re.Pattern[str]] = re.compile(r"^(ST-[\w.]+)")

#: The label an inline string gets. Angle brackets cannot be a file name, so a refusal quoting it
#: cannot be mistaken for a path that failed to open.
INLINE_LABEL: Final[str] = "<ledger>"


class NoOpenSubtaskError(LookupError):
    """No subtask row is open, so there is no subtask whose file the run works on.

    Raised by :meth:`LedgerTexts.require_active`, never by the constructor: a finished task has
    every row closed and is a legitimate, readable ledger. Refusing to *build* the texts would make
    the gate crash on every `DONE` split task, which is the opposite of what the rule is for.
    """


@dataclass(frozen=True)
class Fragment:
    """One text a reader must scan, and the name to quote when it refuses.

    Attributes:
        label: File name for a refusal, or :data:`INLINE_LABEL` for a bare string.
        text: Full contents.
        path: File it was read from, or ``None`` for an inline string.
        unreadable: Whether the file exists and could not be read. Distinct from an empty ``text``, because a
            reader that must not crash on a broken file still has to be able to tell "empty" from "unknown".
    """

    label: str
    text: str
    path: Path | None = None
    unreadable: bool = False


@dataclass(frozen=True)
class LedgerTexts:
    """The main task and its sub-files, in the order a reader must see them.

    Attributes:
        main: The main task — `STATUS:`, `## Task`, `## Report`, the subtask list.
        subfiles: Sub-task files, table order first.
        active: ``ST-<k>`` of the row marked `🔄` (in work), or of the first ``⬜`` row when no row is
            marked, or empty when the ledger has no table (an inline ledger) or every row is closed.
        all_closed: Whether a subtask table exists and none of its rows is open.
        ambiguous: The rows marked `🔄` when more than one is, in table order; empty otherwise.
    """

    main: Fragment
    subfiles: tuple[Fragment, ...] = ()
    active: str = ""
    all_closed: bool = False
    ambiguous: tuple[str, ...] = ()
    _by_subtask: dict[str, Fragment] = field(default_factory=dict, repr=False, compare=False)

    def texts(self) -> tuple[Fragment, ...]:
        """Every fragment, main first.

        Returns:
            The fragments a reader scans when no single one is enough.
        """
        return (self.main, *self.subfiles)

    def records(self) -> tuple[Fragment, ...]:
        """Fragments that may carry ``### H<n>`` / ``### F<n>`` records.

        Identical to :meth:`texts` today, and kept as its own name because the two sets are
        allowed to diverge: a future main-task-only marker has somewhere to say so.

        Returns:
            Main task followed by every sub-file.
        """
        return self.texts()

    @property
    def is_split(self) -> bool:
        """Whether any sub-file exists, i.e. the ledger is in the four-part shape."""
        return bool(self.subfiles)

    def fragment_of(self, subtask_id: str) -> Fragment | None:
        """The sub-file that carries one sub-task.

        Args:
            subtask_id: ``ST-<k>`` as the main task's table spells it.

        Returns:
            The fragment, or ``None`` when no file for that sub-task was found.
        """
        return self._by_subtask.get(subtask_id)

    def active_fragment(self) -> Fragment | None:
        """The sub-file of the open sub-task, when there is one.

        Returns:
            The fragment, or ``None`` for an inline ledger or a task with no open row.
        """
        return self._by_subtask.get(self.active) if self.active else None

    def require_active(self) -> Fragment:
        """The active sub-file, or a refusal naming the table.

        Returns:
            The fragment the run is working on.

    Raises:
            NoOpenSubtaskError: When the table exists and no row is open. The message names the
                table, because the fix is a marker there, not a file that failed to parse.
            AmbiguousSubtaskError: When more than one row carries :data:`IN_WORK_MARKER`.
        """
        fragment = self.active_fragment()
        if fragment is not None:
            return fragment
        if self.ambiguous:
            raise AmbiguousSubtaskError(
                f"{self.main.label} marks more than one subtask `{IN_WORK_MARKER}` ("
                + ", ".join(self.ambiguous)
                + f"). `{IN_WORK_MARKER}` means \"this run is on this row now\", so at most one row "
                "may carry it. Leave one in work and put the others back to `⬜` (queued) or "
                "`⚠️` (partial, remainder enumerable)."
            )
        if self.all_closed:
            raise NoOpenSubtaskError(
                f"every subtask row in {self.main.label} is closed (`✅`, `⏭` or `❌`), so there is "
                "no subtask this run works on. Mark the remaining one `⬜` (open) or `⚠️` (partial "
                "with an enumerable remainder) — a closed row cannot carry a hypothesis."
            )
        raise NoOpenSubtaskError(
            f"{self.main.label} has no subtask table, so no subtask file could be selected. Write "
            "the four-part task: description, phase-1 results, subtask list with status markers, "
            "and the report (§5.3a)."
        )

    def with_active(self, subtask_id: str, *, all_closed: bool) -> LedgerTexts:
        """A copy carrying the resolved active sub-task.

        Args:
            subtask_id: ``ST-<k>`` to mark active, or empty when there is none.
            all_closed: Whether the table exists with no open row.

        Returns:
            This object with ``active`` and ``all_closed`` set.
        """
        return replace(self, active=subtask_id, all_closed=all_closed)

    def in_work_rows(self, rows: list[tuple[str, str]]) -> list[str]:
        """The rows whose marker says the run is on them.

        Args:
            rows: ``(id, cell)`` pairs in table order.

        Returns:
            Ids carrying :data:`IN_WORK_MARKER`, in table order: empty, one, or — the state that is a
            refusal — more than one.
        """
        return [row_id for row_id, cell in rows if markers_of(cell) == IN_WORK_MARKER]

    def with_ambiguous(self, subtask_ids: tuple[str, ...]) -> LedgerTexts:
        """A copy carrying the rows that all claim to be in work.

        Args:
            subtask_ids: The `🔄` rows, in table order.

        Returns:
            This object with ``ambiguous`` set.
        """
        return replace(self, ambiguous=subtask_ids)


def subtask_id_of(path: Path) -> str:
    """``ST-<k>`` from a sub-task file name.

    Args:
        path: A file inside the task's own directory.

    Returns:
        The id as the task table spells it, or an empty string when the name carries none.
    """
    match = _SUBTASK_ID_RE.match(path.stem)
    return match.group(1) if match else ""


def parent_of(cell: str) -> str:
    """The subtask a row was created to break down, from its own cell.

    Decomposition is flat (2026-11-30 02:04): every subtask is a file of the main task, and one created to
    divide another carries the marker `(for ST-<k>)` in its row. This reads that marker — it does not
    create a second list, and it does not nest a directory.

    Args:
        cell: The subtask column of a row, e.g. ``"part 2 (for ST-3)"``.

    Returns:
        ``ST-<k>`` of the parent, or an empty string when the row is a top-level subtask.
    """
    match = re.search(_PARENT_PATTERN, cell)
    return match.group(1) if match else ""


def children_of(rows: "list[tuple[str, str]]", parent: str) -> list[str]:
    """The subtasks a given subtask was decomposed into.

    Args:
        rows: ``(id, cell)`` pairs in table order.
        parent: The subtask whose decomposition to list.

    Returns:
        Child ids in table order.
    """
    return [row_id for row_id, cell in rows if parent_of(cell) == parent]


def task_directory(ledger: Path) -> Path:
    """The directory a ledger's sub-tasks live in (spec §5.3a).

    The name is the task number only — ``tasks/TASK-086/`` for ``tasks/TASK-086-…md``, never the
    whole file stem: the stem put the scan in a directory that does not exist, and the gate then
    reported a clean task while three sub-files sat unread.

    **A dotted number is part of the number.** `TASK-090.1-split.md` and `TASK-090-other.md` are different
    runs, and this repository uses dotted ids (`tasks/TASK-079.1-…`). The pattern used to stop at the first
    non-digit, so the reader looked in `TASK-090/` while `ledger.task_directory` — the writer — created
    `TASK-090.1/`. The writer is the one that makes the directory, so the reader follows it (TASK-090
    CR-43); `probes/cr43_dotted_directory.py` compares the two.

    Args:
        ledger: Ledger file.

    Returns:
        The directory; it may not exist.
    """
    # Mirror ledger (TASK-091): ``.dg_bug_fixer/tasks/<id>/main.md`` — sub-files sit *beside*
    # ``main.md``, not under a nested ``main/`` directory named after the stem.
    if ledger.name == "main.md" and ".dg_bug_fixer" in ledger.resolve().parts:
        return ledger.parent
    match = re.match(r"(TASK-\d+(?:\.\d+)*)", ledger.stem)
    return ledger.parent / (match.group(1) if match else ledger.stem)


def record_files(ledger: Path) -> list[Path]:
    """Sub-task files, which are the only files that may carry record headings.

    ``ST-*.md`` one level under the task directory, and **no deeper**: a subtask of a subtask is not a
    shape this plugin reads (see :data:`MAX_DEPTH`). Deliberately **not** every ``.md`` there either:
    ``findings/`` and ``handoff-*.md`` reuse the same ``### F<n> —`` heading for their own purposes,
    measured over ``TASK-086/``.

    Args:
        ledger: Ledger file.

    Returns:
        Existing files, sorted. Empty when the task has no sub-task directory.
    """
    folder = task_directory(ledger)
    if not folder.is_dir():
        return []
    return [path for path in sorted(folder.glob("ST-*.md")) if path.is_file()]


def _read(path: Path) -> Fragment:
    """Read one file into a fragment.

    An unreadable sub-file becomes an empty fragment rather than an exception, and is **marked**: the secret
    scan already refuses that case with a message naming the file, and a reader crashing on it would replace a
    useful refusal with a traceback. But an empty text is not the same statement as an unread one — measured,
    a guard that decided from the empty fragment answered "no attempt yet" and would have re-probed a
    hypothesis already paid for (ST-6 Q4) — so the flag travels with the fragment.

    Args:
        path: File to read.

    Returns:
        The fragment.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return Fragment(label=path.name, text="", path=path, unreadable=True)
    return Fragment(label=path.name, text=text, path=path)


#: The documented status markers (§5.3a), **one owner**: the gate imports this set, because the table is
#: read by two parsers and a second copy is how they drifted (measured: `⚠️` is two code points, the loader's
#: one-code-point slice dropped it, and a table open only at `⚠️` then resolved no active subtask).
SUBTASK_MARKERS: Final[frozenset[str]] = frozenset({"✅", "⚠️", "⬜", "🔄", "⏭", "❌"})

#: Markers that mean "the gate may treat this sub-task as closed". Everything else is open.
CLOSED_SUBTASK_MARKERS: Final[frozenset[str]] = frozenset({"✅", "⏭", "❌"})

#: The marker that says **this run is on this row now**. At most one row may carry it: a pointer that can
#: point twice is not a pointer, and the resolver refuses rather than taking the first.
IN_WORK_MARKER: Final[str] = "🔄"


class AmbiguousSubtaskError(LookupError):
    """More than one row says the run is on it.

    Raised by :meth:`LedgerTexts.require_active`, never by the constructor: a ledger in that state is still
    readable, and refusing to build the texts would make the gate crash on the file it must report about.
    """


def markers_of(cell: str) -> str:
    """The marker at the front of a status cell, as the gate reads it.

    The gate keeps the first token of the cell; the order reader below must not decide a row is not a row by
    slicing one code point, because `⚠️` is two. This is the one place both readings can agree, so it lives
    here rather than being written twice.

    Args:
        cell: The fourth cell of a subtask row, e.g. ``"⚠️ no progress in 5 visits"``.

    Returns:
        The marker, or an empty string when the cell does not begin with a documented one.
    """
    stripped = cell.strip()
    token, _, _rest = stripped.partition(" ")
    if token in SUBTASK_MARKERS:
        return token
    # A cell whose marker is followed by no space (`| ✅done |`) still begins with a documented marker —
    # the gate splits on the first space and reads the joined `✅done`, so the fallback is by length, and
    # longest-first so `⚠️` is not read as nothing.
    for marker in sorted(SUBTASK_MARKERS, key=len, reverse=True):
        if stripped.startswith(marker):
            return marker
    return ""


def _order_of(main_text: str) -> tuple[str, ...]:
    """Sub-task ids in the order the main task's table lists them.

    Read from text the caller already has, never from a second open: a ledger is opened once per call,
    because the gate runs on every tool call and a redundant read is paid on every one of them.

    Args:
        main_text: Contents of the main task.

    Returns:
        Ids in table order, empty when there is no table. Parsed here rather than imported from the gate:
        the gate imports this module, so the dependency runs one way.
    """
    order: list[str] = []
    for line in main_text.splitlines():
        match = _SUBTASK_ROW_RE.match(line)
        if match is None:
            continue
        if markers_of(match.group(4)):
            order.append(match.group(1))
    return tuple(order)


def subtask_order(main_text: str) -> tuple[str, ...]:
    """The subtask ids of the main task's table, in table order.

    Public name for the reader the loader uses: a caller that wants "which rows are rows" must get the same
    answer here as the gate gets, and a test comparing the two parsers needs somewhere to look.

    Args:
        main_text: Contents of the main task.

    Returns:
        Ids in table order.
    """
    return _order_of(main_text)


#: A sub-task row of the status table (§5.3a). Same shape the gate parses, kept local so this module
#: does not import the gate that imports it.
_SUBTASK_ROW_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|\s*\*{0,2}(ST-[\w.]+)\*{0,2}\s*\|([^|]*)\|([^|]*)\|([^|]*)\|"
)


def load(ledger: Path, *, order: tuple[str, ...] = ()) -> LedgerTexts:
    """Read the main task and its sub-files into one object.

    Active-subtask resolution is not done here: it needs the subtask table, which the gate parses.
    The caller sets it with :meth:`LedgerTexts.with_active`.

    Args:
        ledger: Ledger file.
        order: Sub-task ids in the order the main task's table lists them. When empty, the order is read
            from the main task's own text. Files the table does not name keep their file-name order
            after the named ones.

    Returns:
        The fragments, main first.
    """
    main = _read(ledger)
    ranked_ids = order or _order_of(main.text)
    files = record_files(ledger)
    ranked: dict[str, int] = {subtask: index for index, subtask in enumerate(ranked_ids)}
    keyed = [(subtask_id_of(path), path) for path in files]
    keyed.sort(
        key=lambda item: (
            ranked.get(item[0], len(ranked)),
            item[0],
            str(item[1]),
        )
    )
    subfiles = tuple(_read(path) for _, path in keyed)
    by_subtask: dict[str, Fragment] = {}
    for (subtask, _), fragment in zip(keyed, subfiles):
        if subtask:
            by_subtask.setdefault(subtask, fragment)
    return LedgerTexts(
        main=main,
        subfiles=subfiles,
        _by_subtask=by_subtask,
    )


def inline(text: str) -> LedgerTexts:
    """A single-text ledger, for a caller that already holds the contents.

    Args:
        text: Full ledger contents.

    Returns:
        One-fragment texts, identical in behaviour to the pre-split readers.
    """
    return LedgerTexts(main=Fragment(label=INLINE_LABEL, text=text))


def fragments(source: str | LedgerTexts) -> tuple[Fragment, ...]:
    """Adapt either input shape to a tuple of fragments.

    The one adapter every reader uses: a ``str`` is still a legal argument, because that is what the
    callers written before the split pass, and a second parser would drift from the first.

    Args:
        source: Ledger contents, or the multi-file object.

    Returns:
        Fragments to scan, in reading order.
    """
    if isinstance(source, LedgerTexts):
        return source.texts()
    return (Fragment(label=INLINE_LABEL, text=source),)


def joined(source: str | LedgerTexts) -> str:
    """Every fragment as one string, in reading order.

    For the few rules that are genuinely about "the text" rather than about a block — a marker that
    must appear somewhere in the run. Block-scoped readers must not use this: ``_block_body`` bounds
    a block by the next heading, and a seam between two files is not a heading.

    Args:
        source: Ledger contents, or the multi-file object.

    Returns:
        Fragments joined by a blank line.
    """
    return "\n\n".join(fragment.text for fragment in fragments(source))
