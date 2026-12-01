"""Project-local selection of the ledger the bug-fixer should track."""

from __future__ import annotations

from pathlib import Path

from . import perms

SELECTOR_RELATIVE_PATH = Path(".dg_bug_fixer") / "active-ledger"


class ActiveLedgerError(ValueError):
    """Raised when the active-ledger selector is missing, invalid, or unsafe."""


def selector_path(project: Path) -> Path:
    """Return the selector path for a project.

    Args:
        project: Project root.

    Returns:
        The project-local selector file.
    """
    return project.resolve() / SELECTOR_RELATIVE_PATH


def _project_path(project: Path, raw_ledger: str) -> Path:
    """Resolve a user-supplied ledger path inside the project."""
    candidate = Path(raw_ledger).expanduser()
    if not candidate.is_absolute():
        candidate = project / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(project)
    except ValueError as error:
        raise ActiveLedgerError(
            f"ledger {resolved} is outside project {project}"
        ) from error
    return resolved


def select(project: Path, raw_ledger: str) -> Path:
    """Persist the ledger selected for subsequent gate and doctor calls.

    Args:
        project: Project root.
        raw_ledger: Absolute or project-relative ledger path.

    Returns:
        The resolved selected ledger.

    Raises:
        ActiveLedgerError: If the ledger does not exist or is outside the project.
    """
    root = project.expanduser().resolve()
    ledger = _project_path(root, raw_ledger)
    if not ledger.is_file():
        raise ActiveLedgerError(f"ledger does not exist: {ledger}")
    target = selector_path(root)
    perms.ensure_dir(target.parent)
    perms.write_created(target, f"{ledger}\n")
    return ledger


def read(project: Path) -> Path | None:
    """Read and validate the selected ledger, if a selector exists.

    Args:
        project: Project root.

    Returns:
        The resolved selected ledger, or ``None`` when no selector exists.

    Raises:
        ActiveLedgerError: If the selector is empty, malformed, or points outside
            the project or at a missing file.
    """
    root = project.expanduser().resolve()
    target = selector_path(root)
    if not target.exists():
        return None
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        raise ActiveLedgerError(f"active-ledger selector is empty: {target}")
    ledger = _project_path(root, raw)
    if not ledger.is_file():
        raise ActiveLedgerError(f"selected ledger does not exist: {ledger}")
    return ledger
