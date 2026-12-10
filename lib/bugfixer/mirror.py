"""Mirror a user task file into ``.dg_bug_fixer/tasks/<id>/`` (TASK-091 ST-3).

The user's file is read once and never rewritten by the mirror step. Status markers and
phase transitions live only in the mirror. A ``.source.json`` beside ``main.md`` holds the
sha256 of the user's file for the phase-3 check.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from . import ledger, out_of_project, perms

#: Exit: mirror matches the recorded hash.
EXIT_OK: Final[int] = 0

#: Exit: user's file changed since the mirror was built (nothing written).
EXIT_CHANGED: Final[int] = 3

#: Exit: user's file is gone.
EXIT_GONE: Final[int] = 4

#: Exit: usage / hard failure.
EXIT_REFUSED: Final[int] = 2

_SUBTASK_ROW_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|[^\n]*\|$",
    re.MULTILINE,
)
_SUBTASK_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:ST-[\w.]+|\d+(?:\.\d+)*)$",
)
_SUBTASK_MARKER_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:✅|⚠️|⬜|🔄|⏭|❌)(?:\s|$)",
)
_TITLE_RE: Final[re.Pattern[str]] = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_TASK_SECTION_RE: Final[re.Pattern[str]] = re.compile(
    r"^##[ \t]+Task\b.*?\n(.*?)(?=^##[ \t]|\Z)",
    re.MULTILINE | re.DOTALL,
)
_REPORT_INLINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^##[ \t]+Report[ \t]+[—–\-].*$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class MirrorResult:
    """What one mirror call produced."""

    root: Path
    main: Path
    subtasks: tuple[Path, ...]
    source: Path
    user_hash: str


def task_id_of(user_file: Path) -> str:
    """Derive ``TASK-090`` from ``TASK-090-….md``.

    Args:
        user_file: User's task path.

    Returns:
        Task id used as the mirror directory name.
    """
    stem = user_file.stem
    match = re.match(r"(TASK-[\d.]+)", stem, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    return stem


def mirror_root(project: Path, task_id: str) -> Path:
    """``.dg_bug_fixer/tasks/<id>/`` under the project.

    Args:
        project: Project root.
        task_id: Task id.

    Returns:
        Mirror directory path.
    """
    return project / ".dg_bug_fixer" / "tasks" / task_id


def _sha256(path: Path) -> str:
    """Hex digest of a file's bytes."""
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _project_of(user_file: Path) -> Path:
    """Nearest ancestor with ``bug-fixer.project.md``, else the file's parent chain to ``.git``."""
    for base in [user_file.parent, *user_file.parents]:
        if (base / "bug-fixer.project.md").is_file() or (base / ".git").exists():
            return base
    return user_file.parent


def _parse_subtasks(text: str) -> list[tuple[str, str, str]]:
    """Return ``(id, title, status)`` rows from the user's subtask table."""
    found: list[tuple[str, str, str]] = []
    for match in _SUBTASK_ROW_RE.finditer(text):
        cells = [cell.strip() for cell in match.group(0).strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        subtask_id = cells[0].strip("*").strip()
        if not _SUBTASK_ID_RE.fullmatch(subtask_id):
            continue
        status = next(
            (cell for cell in reversed(cells[2:]) if _SUBTASK_MARKER_RE.match(cell)),
            "",
        )
        if not status:
            continue
        found.append((subtask_id, cells[1].strip(), status))
    return found


def _task_description(text: str) -> str:
    """Body of ``## Task``, or the whole text if the heading is missing."""
    match = _TASK_SECTION_RE.search(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def _title(text: str, task_id: str) -> str:
    """First ``#`` heading, or the task id."""
    match = _TITLE_RE.search(text)
    return match.group(1).strip() if match else task_id


def _subtask_path_for_id(paths: list[Path], st_id: str) -> Path | None:
    """Resolve ``ST-n`` to a subtask path without matching ``ST-10`` as ``ST-1``.

    Args:
        paths: Candidate subtask files.
        st_id: Id such as ``ST-1`` or ``ST-10``.

    Returns:
        The matching path, or ``None``.
    """
    exact = f"{st_id}.md"
    prefix = f"{st_id}-"
    for path in paths:
        name = path.name
        if name == exact or name.startswith(prefix):
            return path
    return None


def _sync_allowlist_block(main: Path, user_text: str) -> None:
    """Carry the operator's fenced block into main.md without regenerating live state.

    A malformed block is a hard error: a mirror that silently dropped it would make the gate
    read a different task from the one the operator approved.
    """
    line = (
        out_of_project.line_of(user_text, project=_project_of(main))
        if out_of_project.has_block(user_text)
        else None
    )
    body = main.read_text(encoding="utf-8")
    updated = out_of_project.replace_block(body, line)
    if updated != body:
        main.write_text(updated, encoding="utf-8")


def build_mirror(user_file: Path, *, project: Path | None = None) -> MirrorResult:
    """Create or refresh the mirror from the user's file without modifying that file.

    Args:
        user_file: Existing user task path.
        project: Project root; discovered when omitted.

    Returns:
        Paths written.

    Raises:
        FileNotFoundError: When the user file is missing.
        ValueError: When the description cannot be taken from the file.
    """
    user_file = user_file.resolve()
    if not user_file.is_file():
        raise FileNotFoundError(user_file)
    root_project = project or _project_of(user_file)
    text = user_file.read_text(encoding="utf-8")
    before = user_file.read_bytes()
    task_id = task_id_of(user_file)
    root = mirror_root(root_project, task_id)
    perms.ensure_dir(root)
    title = _title(text, task_id)
    description = _task_description(text)
    if not description.strip():
        raise ValueError("user task has an empty ## Task section")
    subtasks = _parse_subtasks(text)
    titles = tuple(title_ for _, title_, _ in subtasks) if subtasks else ()
    statuses = tuple(status for _, _, status in subtasks) if subtasks else ()

    main = root / "main.md"
    created_main = not main.is_file()
    if created_main:
        main_body = ledger.main_task_text(
            title=title,
            description=description,
            subtasks=titles,
            ledger=main,
            subtask_statuses=statuses,
        )
        # Keep STATUS / Phase gate lines from the user file at the top of main.md when present.
        preamble_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("STATUS:") or stripped.lower().startswith("phase gate:"):
                preamble_lines.append(stripped)
            elif stripped.startswith("#") or stripped.startswith("|") or (
                stripped
                and not stripped.startswith(">")
                and (
                    stripped.startswith("Attempt ")
                    or stripped.startswith("Counter reset")
                )
            ):
                break
        if preamble_lines:
            main_body = "\n".join(preamble_lines) + "\n\n" + main_body
        main.write_text(main_body, encoding="utf-8")
        main.chmod(perms.FILE_MODE)
    # TASK-092 ST-2: an existing main.md is live run state — never regenerate it.
    # TASK-120: only the operator's fenced allowlist block is refreshed from the user file.
    _sync_allowlist_block(main, text)

    written: list[Path] = []
    for index, (st_id, st_title, _) in enumerate(subtasks, start=1):
        name = ledger.subtask_file_name(index, st_title)
        path = root / name
        if not path.exists():
            path.write_text(
                ledger.SUBTASK_HEADING.format(subtask=st_id, title=st_title),
                encoding="utf-8",
            )
            path.chmod(perms.FILE_MODE)
        written.append(path)

    # Move inline ## Report — ST-n sections into the matching sub-file when present.
    # Only on first mirror (or when the sub-file has no ## Report yet) so re-mirror does not
    # duplicate bodies (TASK-092 ST-2).
    if created_main:
        for match in _REPORT_INLINE_RE.finditer(text):
            heading = match.group(0)
            st_match = re.search(r"ST-[\w.]+", heading)
            if not st_match:
                continue
            st_id = st_match.group(0)
            start = match.end()
            next_h = re.search(r"^##[ \t]", text[start:], re.MULTILINE)
            body = text[start : start + next_h.start()] if next_h else text[start:]
            target = _subtask_path_for_id(written, st_id)
            if target is None:
                continue
            existing = target.read_text(encoding="utf-8")
            if re.search(r"^##[ \t]+Report\b", existing, re.MULTILINE):
                continue
            target.write_text(
                existing + "\n## Report\n" + body.strip() + "\n",
                encoding="utf-8",
            )

    digest = _sha256(user_file)
    source = root / ".source.json"
    _write_source_json(source, user_file=user_file, task_id=task_id, digest=digest)

    after = user_file.read_bytes()
    if after != before:
        raise RuntimeError("mirror step mutated the user file — refusing to continue")

    return MirrorResult(
        root=root,
        main=main,
        subtasks=tuple(written),
        source=source,
        user_hash=digest,
    )


def check_mirror(user_file: Path, *, project: Path | None = None) -> int:
    """Compare the user's file to the recorded hash.

    Args:
        user_file: User task path.
        project: Project root.

    Returns:
        :data:`EXIT_OK`, :data:`EXIT_CHANGED`, :data:`EXIT_GONE`, or :data:`EXIT_REFUSED`.
    """
    user_file = user_file.resolve()
    if not user_file.is_file():
        return EXIT_GONE
    root_project = project or _project_of(user_file)
    root = mirror_root(root_project, task_id_of(user_file))
    source = root / ".source.json"
    if not source.is_file():
        return EXIT_REFUSED
    recorded = json.loads(source.read_text(encoding="utf-8"))
    if recorded.get("sha256") != _sha256(user_file):
        return EXIT_CHANGED
    return EXIT_OK


def _write_source_json(
    source: Path,
    *,
    user_file: Path,
    task_id: str,
    digest: str | None = None,
) -> None:
    """Write or refresh ``.source.json`` for the user file hash (TASK-092 ST-5).

    Args:
        source: Path of ``.source.json``.
        user_file: User task path.
        task_id: Task id.
        digest: Precomputed sha256, or ``None`` to hash now.
    """
    payload: dict[str, Any] = {
        "path": str(user_file.resolve()),
        "sha256": digest if digest is not None else _sha256(user_file),
        "mtime": user_file.stat().st_mtime,
        "size": user_file.stat().st_size,
        "task_id": task_id,
    }
    source.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    source.chmod(perms.FILE_MODE)


def append_brief_report(
    user_file: Path,
    *,
    subtask: str,
    verdict: str,
    full_report_path: Path,
    project: Path | None = None,
) -> None:
    """Append a brief report pointer to the user's file (write-back).

    After a successful append, refreshes ``.source.json`` so ``mirror --check`` stays
    exit 0 (TASK-092 ST-5).

    Args:
        user_file: Existing user task path to receive the brief pointer.
        subtask: ``ST-k``.
        verdict: One-line verdict.
        full_report_path: Path of the full report in the mirror.
        project: Project root; discovered when omitted.
    """
    if not user_file.is_file():
        raise FileNotFoundError(user_file)
    if not full_report_path.is_file():
        raise FileNotFoundError(full_report_path)
    user_file = user_file.resolve()
    block = (
        f"\n\n## Bug-fixer report — {subtask}\n\n"
        f"{verdict.strip()}\n\n"
        f"Full report: `{full_report_path}`\n"
    )
    with user_file.open("a", encoding="utf-8") as handle:
        handle.write(block)
    if block.strip() not in user_file.read_text(encoding="utf-8"):
        raise RuntimeError("brief report write-back was not persisted")
    root_project = project or _project_of(user_file)
    task_id = task_id_of(user_file)
    source = mirror_root(root_project, task_id) / ".source.json"
    if source.is_file() or mirror_root(root_project, task_id).is_dir():
        _write_source_json(source, user_file=user_file, task_id=task_id)


def remove_mirror(project: Path, task_id: str) -> None:
    """Delete a mirror directory (tests / uninstall helpers)."""
    root = mirror_root(project, task_id)
    if root.is_dir():
        shutil.rmtree(root)
