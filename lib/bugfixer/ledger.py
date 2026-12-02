"""Create a task ledger and its subtask files (TASK-089 ST-5, §5.3a).

Until now nothing created the shape. `bugfixer init` writes the project contract, and the ledger — with its
four parts and its subtasks — appeared only when the agent happened to write a file with the right headings.
That is why the shape could be specified, implemented in the readers, and still not be what a run produces:
an artefact nobody creates is an artefact every session reinvents.

This module owns the one creation path, and it is deliberately small:

* the **main task** gets the four parts, empty except for what the caller already knows;
* every subtask named on the command line gets its file, with a heading and nothing else;
* the subtask table in the main task names those files, so the gate can resolve the active one;
* an existing file is **never** replaced. A ledger holds a run's history, and a command that overwrites
  it would be the most expensive typo in the plugin.

What this does not do: it does not decide how many subtasks there should be. `M` changes every economics
number the shape has, and picking it for the operator would hide that decision inside a default — the one
thing `.cursor/rules/no-silent-required-defaults.mdc` forbids.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from . import ledger_texts, perms

#: The four parts, as headings. Order matters to a reader; the gate does not require it.
PARTS: Final[tuple[str, ...]] = (
    "## Task",
    "## Phase 1 results",
    "## Clarifications",
    "## Subtasks",
    "## Report",
)

#: A subtask file's first line. Not a record: it says what the file is for, and the first `### F<n>`
#: appended under it is the subtask's own work.
SUBTASK_HEADING: Final[str] = "# {subtask} — {title}\n"

#: The status cell of every subtask at creation. `⬜` is the marker that makes a row active.
OPEN: Final[str] = "⬜ open"

#: The row template of the main task's subtask table (§5.3a).
ROW: Final[str] = "| {id} | {title} | [`{file}`]({relative}) | {status} |\n"


@dataclass(frozen=True)
class Created:
    """What one creation call did, per path.

    Attributes:
        path: File that was written.
        action: ``written`` or ``kept`` — an existing file is reported, never replaced.
    """

    path: Path
    action: str


def _clamp(path: Path) -> None:
    """Clamp a file this module created to the plugin's mode policy.

    Args:
        path: File just written.
    """
    path.chmod(perms.FILE_MODE)


def task_directory(ledger: Path) -> Path:
    """The directory a ledger's subtask files live in.

    Delegates to :func:`bugfixer.ledger_texts.task_directory` rather than re-deriving the number: the two
    used to be separate implementations, and they disagreed on a dotted id — the writer created
    `TASK-090.1/` while the reader looked in `TASK-090/` (TASK-090 CR-43). One function cannot disagree
    with itself.

    Args:
        ledger: Main task path.

    Returns:
        ``tasks/TASK-086`` for ``tasks/TASK-086-something.md``: the number only, because the whole stem
        would name a directory that does not exist.
    """
    return ledger_texts.task_directory(ledger)


def subtask_file_name(index: int, title: str) -> str:
    """The file name for one subtask.

    The id is what the gate parses; the slug is for a human reading the directory listing, and a title
    with no usable characters yields the id alone rather than a name of dashes.

    Args:
        index: 1-based subtask number.
        title: One-line title.

    Returns:
        A file name ending in ``.md``.
    """
    slug = "-".join(
        part for part in "".join(
            character if character.isalnum() else "-" for character in title.lower()
        ).split("-")
        if part
    )
    return f"ST-{index}-{slug}.md" if slug else f"ST-{index}.md"


def main_task_text(
    *,
    title: str,
    description: str,
    subtasks: tuple[str, ...],
    ledger: Path,
    subtask_statuses: tuple[str, ...] | None = None,
) -> str:
    """Render the main task: the four parts, with the subtask table already filled in.

    Args:
        title: The task's name, for the heading.
        description: The operator's own words. Kept verbatim: `## Task` is the reference point, and a
            creation command that rewrote it would be the drift the gate warns about.
        subtasks: One-line titles, in the order they are to be worked on.
        ledger: The main task's path, which decides the directory the table links into. It is not derived
            from `title`: the sub-files live beside the ledger, under the task number.
        subtask_statuses: Existing status cells to preserve when mirroring an operator task. New ledgers
            omit this argument and start every subtask as open.

    Returns:
        The file's contents.
    """
    folder = task_directory(ledger)
    same_dir = folder.resolve() == ledger.parent.resolve()
    rows = "".join(
        ROW.format(
            id=f"ST-{index}",
            title=subtask,
            file=subtask_file_name(index, subtask),
            # Normal ledger: link into ``<task-number>/ST-n-….md`` beside the ledger file.
            # Mirror ``main.md`` (TASK-091): sub-files live *in the same directory* as ``main.md``,
            # so the relative link is the file name alone — not ``main/ST-n-….md``.
            relative=(
                subtask_file_name(index, subtask)
                if same_dir
                else f"{folder.name}/{subtask_file_name(index, subtask)}"
            ),
            status=(
                subtask_statuses[index - 1]
                if subtask_statuses is not None and index - 1 < len(subtask_statuses)
                else OPEN
            ),
        )
        for index, subtask in enumerate(subtasks, start=1)
    )
    return (
        f"# {title}\n\n"
        "## Task\n\n"
        f"{description.strip()}\n\n"
        "## Phase 1 results\n\n"
        "_Filled by phase 1: `FAILING TEST:` and `BASELINE:`._\n\n"
        "## Clarifications\n\n"
        "_Filled by phase 0.3: three to seven `Q:`/`A:` pairs._\n\n"
        "## Subtasks\n\n"
        "| # | Subtask | File | Status |\n"
        "|---|---|---|---|\n"
        f"{rows}\n"
        "## Report\n\n"
        "_Written when the run ends, `DONE` or `LIMIT_REACHED`._\n"
    )


def create(
    ledger: Path,
    *,
    title: str,
    description: str,
    subtasks: tuple[str, ...] = (),
    dry_run: bool = False,
) -> list[Created]:
    """Write a main task and one file per subtask, never replacing anything that exists.

    Args:
        ledger: Main task path. Its parent is created when absent.
        title: The task's name.
        description: The operator's own words, verbatim.
        subtasks: One-line titles. Empty is legal — a task may start without a split, and the gate treats
            a ledger with no table as one text.
        dry_run: When true, report without writing.

    Returns:
        One entry per path, in the order written: the main task first.

    Raises:
        ValueError: When the description is empty. A ledger without the operator's words has no reference
            point, and the fingerprint check would then compare nothing with nothing.
    """
    if not description.strip():
        raise ValueError("a ledger needs the operator's own description in `## Task`")

    done: list[Created] = []
    folder = task_directory(ledger)
    main_text = main_task_text(
        title=title, description=description, subtasks=subtasks, ledger=ledger
    )
    if ledger.exists():
        done.append(Created(path=ledger, action="kept"))
    else:
        if not dry_run:
            perms.ensure_dir(ledger.parent)
            ledger.write_text(main_text, encoding="utf-8")
            _clamp(ledger)
        done.append(Created(path=ledger, action="written"))
    for index, subtask in enumerate(subtasks, start=1):
        path = folder / subtask_file_name(index, subtask)
        if path.exists():
            done.append(Created(path=path, action="kept"))
            continue
        if not dry_run:
            perms.ensure_dir(folder)
            path.write_text(SUBTASK_HEADING.format(subtask=f"ST-{index}", title=subtask), encoding="utf-8")
            _clamp(path)
        done.append(Created(path=path, action="written"))
    return done
