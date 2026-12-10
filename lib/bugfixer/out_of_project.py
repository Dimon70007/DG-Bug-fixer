"""The task file's out-of-project allowlist: one grammar, one hash, strict reads (TASK-120).

The task file is the only source of truth. Mirrors and the journal carry copies and proofs;
neither can invent a path. Every rule about a path lives here so the constructor, the selector
and the gate cannot disagree about what a canonical line means.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable

BEGIN = "<!-- out-of-project-writes:begin -->"
END = "<!-- out-of-project-writes:end -->"
PREFIX = "Out-of-project writes: "
HASH_NAMESPACE = "bug-fixer/out-of-project-writes/v1\n"
SYSTEM_TREES = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/boot",
    "/dev",
    "/System",
    "/Library",
    "/var",
    "/private/etc",
)


class MalformedAllowlistError(ValueError):
    """The block is not the one canonical line the operator could have approved."""


def is_system_tree(path: Path) -> bool:
    """True for a resolved path inside a system tree, whatever the allowlist says."""
    for tree in SYSTEM_TREES:
        base = Path(tree).resolve()
        if path == base or base in path.parents:
            return True
    return False


def _validate(raw: str, *, project: Path) -> Path:
    """Validate one written path and return its resolved form."""
    if not raw or raw in {"/", "~"} or raw != raw.strip():
        raise MalformedAllowlistError(f"invalid path {raw!r}: expected an absolute path or ~/...")
    if any(char in raw for char in (",", " ", "\t", "\n", "\r")):
        raise MalformedAllowlistError(f"invalid path {raw!r}: commas and whitespace are reserved")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise MalformedAllowlistError(f"invalid path {raw!r}: relative paths are not allowed")
    resolved = candidate.resolve()
    root = project.resolve()
    if resolved == root or root in resolved.parents:
        raise MalformedAllowlistError(
            f"invalid path {raw!r}: the project and its ancestors are not allowed"
        )
    if is_system_tree(resolved):
        raise MalformedAllowlistError(f"invalid path {raw!r}: system directories are never allowed")
    return resolved


def constructor(paths: Iterable[str], *, project: Path) -> str:
    """Build the canonical line: validated, deduped by resolved target, sorted by spelling."""
    seen: dict[Path, str] = {}
    for raw in paths:
        seen.setdefault(_validate(raw, project=project), raw)
    if not seen:
        raise MalformedAllowlistError("an empty allowlist cannot be approved")
    return PREFIX + ", ".join(sorted(seen.values()))


def _body_line(text: str) -> str:
    """Read the single body line, rejecting every near miss."""
    if "\r" in text:
        raise MalformedAllowlistError("the task file uses CRLF; the allowlist requires LF")
    lines = text.split("\n")
    starts = [index for index, line in enumerate(lines) if line == BEGIN]
    ends = [index for index, line in enumerate(lines) if line == END]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise MalformedAllowlistError(
            "expected exactly one `out-of-project-writes:begin/end` block in the task file"
        )
    begin, end = starts[0], ends[0]
    for index, line in enumerate(lines):
        if line.startswith(PREFIX) and not begin < index < end:
            raise MalformedAllowlistError(
                f"an `Out-of-project writes:` line outside the block (line {index + 1}) "
                "is not approved"
            )
    body = lines[begin + 1 : end]
    if len(body) != 1 or not body[0].startswith(PREFIX) or body[0] != body[0].strip():
        raise MalformedAllowlistError(
            "the block must hold exactly one canonical `Out-of-project writes:` line"
        )
    return body[0]


def raw_paths(line: str) -> list[str]:
    """Split a validated canonical line back into its written paths."""
    if not line.startswith(PREFIX):
        raise MalformedAllowlistError("not a canonical allowlist line")
    return line[len(PREFIX) :].split(", ")


def line_of(text: str, *, project: Path) -> str:
    """Validate the block and return its exact canonical line."""
    line = _body_line(text)
    raws = raw_paths(line)
    if len(raws) != len(set(raws)):
        raise MalformedAllowlistError("duplicate paths are not a canonical allowlist line")
    resolved = [_validate(raw, project=project) for raw in raws]
    if len(resolved) != len(set(resolved)):
        raise MalformedAllowlistError("duplicate resolved paths are not a canonical allowlist line")
    if line != constructor(raws, project=project):
        raise MalformedAllowlistError("the allowlist line is not in canonical order")
    return line


def selector(text: str, *, project: Path) -> list[Path]:
    """Validate the block and return resolved allowed paths."""
    return [_validate(raw, project=project) for raw in raw_paths(line_of(text, project=project))]


def hash_line(line: str) -> str:
    """The proof hash over a versioned canonical byte string."""
    return hashlib.sha256((HASH_NAMESPACE + line + "\n").encode("utf-8")).hexdigest()


def has_block(text: str) -> bool:
    """Whether the task file contains a fenced block at all (strict read still happens later)."""
    return BEGIN in text or END in text


def render_block(line: str) -> str:
    """The three-line fenced block for a canonical line."""
    return f"{BEGIN}\n{line}\n{END}\n"


def replace_block(text: str, line: str | None) -> str:
    """Replace the block in `text`, or remove it when `line` is None.

    Only the fenced region changes: every other byte of the task file survives.
    """
    pattern = re.compile(re.escape(BEGIN) + r"\n.*?\n" + re.escape(END) + r"\n?", re.DOTALL)
    if line is None:
        return pattern.sub("", text)
    if pattern.search(text):
        return pattern.sub(render_block(line), text, count=1)
    separator = "" if text.endswith("\n") or not text else "\n"
    return text + separator + render_block(line)
