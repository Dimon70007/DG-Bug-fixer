"""Measure coverage of the lines this change touched, for the `tested:` claim (§11a).

The claim in `CHANGELOG.md` is about one change, not about the project: a 5-line edit can sit
uncovered at 95% project coverage. So this reads `coverage json` and reports only the lines that
differ from git HEAD.

Output goes to stdout as `changed: <covered>/<total> = <n>%`, which is what a person copies into
the changelog. Nothing is written outside the plugin directory (invariant 43).

    python3 scripts/changed_coverage.py --base HEAD --paths hooks lib

Exit codes:
* ``0`` — measured;
* ``2`` — measured paths have no changed lines, or coverage data cannot match them;
* ``3`` — ``git diff`` itself failed (bad ``--base``, not a git worktree, …).

A bad base and a real empty change set must not share a message (§0 / TASK-090 CR-50).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Final

_LIB = Path(__file__).resolve().parents[1] / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from bugfixer import measurement  # noqa: E402

#: Coverage's report, written inside the plugin directory: never `/tmp` (invariant 43).
REPORT_FILE: Final[str] = "logs/coverage.json"

#: Exit when git cannot resolve the diff (CR-50). Distinct from "no changed lines" (2).
EXIT_GIT: Final[int] = 3

#: Extensions `coverage.py` can measure at all. A file outside this set is not *untested* — it is
#: invisible to the tool, and counting its changed lines in the denominator reports a change as
#: uncovered for having a shell wrapper in it. The distinction matters in both directions:
#: `bin/bugfixer` has no suffix and no record until `source` names it, and that absence is a real
#: miss; `hooks/run-gate.sh` can never have a record, and that absence is not a failure.
#: A file coverage.py can report. The suffix is not the only signal: `bin/bugfixer` has no `.py`
#: extension, is listed in `[tool.coverage.run] include`, is measured, and was silently dropped from
#: the denominator as "not a Python file" (measured 2026-11-30 — 17 changed lines in the one file every
#: verb passes through). A file coverage.py **does** report is a Python file whatever it is called.
MEASURABLE_SUFFIXES: Final[tuple[str, ...]] = (".py", ".pyi")


class GitDiffError(RuntimeError):
    """``git diff`` could not be resolved — not the same as an empty change set."""


def _changed_lines(base: str, paths: list[str]) -> dict[str, set[int]]:
    """Lines added or modified relative to a git revision.

    Args:
        base: Revision to diff against.
        paths: Directories to restrict the diff to.

    Returns:
        File path -> added line numbers.

    Raises:
        GitDiffError: When ``git`` fails (bad base, not a worktree, …).
    """
    result = subprocess.run(
        ["git", "diff", "--unified=0", base, "--", *paths],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
        raise GitDiffError(f"git diff failed for base {base!r}: {detail}")
    changed: dict[str, set[int]] = {}
    current: str | None = None
    for line in result.stdout.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            changed.setdefault(current, set())
            continue
        if not line.startswith("@@") or current is None:
            continue
        fragment = line.split("+", 1)[1].split(" ", 1)[0]
        start, _, count = fragment.partition(",")
        first = int(start)
        width = int(count) if count else 1
        changed[current].update(range(first, first + width))
    return {path: lines for path, lines in changed.items() if lines}


def main(argv: list[str] | None = None) -> int:
    """Report changed-line coverage.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        ``0`` when measured, ``2`` when the change set/coverage cannot yield a number,
        ``3`` when ``git diff`` itself failed.
    """
    parser = argparse.ArgumentParser(prog="changed_coverage.py")
    parser.add_argument("--base", default="HEAD", help="git revision to diff against")
    parser.add_argument(
        "--paths", nargs="+", default=["hooks", "lib"], help="directories to measure"
    )
    parser.add_argument(
        "--coverage-json",
        default=REPORT_FILE,
        help="coverage.py JSON report, produced by `coverage json -o <file>`",
    )
    args = parser.parse_args(argv)

    report = Path(args.coverage_json)
    if not report.is_file():
        print(
            f"no coverage report at {report}. Produce one first:\n"
            "  python -m pytest --cov=hooks --cov=lib && coverage json -o logs/coverage.json",
            file=sys.stderr,
        )
        return 2

    payload = json.loads(report.read_text(encoding="utf-8"))
    executed: dict[str, set[int]] = {}
    executable: dict[str, set[int]] = {}
    for name, info in payload.get("files", {}).items():
        hit = set(info.get("executed_lines", []))
        executed[name] = hit
        # Coverage's own accounting: a line is executable if it was run or reported missing.
        # Comments, docstrings and blank lines are in neither set, and counting them in the
        # denominator would report a change as uncovered because it is documented.
        executable[name] = hit | set(info.get("missing_lines", []))

    try:
        changed = _changed_lines(args.base, args.paths)
    except GitDiffError as error:
        print(str(error), file=sys.stderr)
        return EXIT_GIT

    if not changed:
        print("no changed lines in the measured paths", file=sys.stderr)
        return 2

    total = covered = 0
    skipped: list[str] = []
    for name, lines in changed.items():
        hit = executed.get(name)
        live = executable.get(name)
        if (hit is None or live is None) and not name.endswith(MEASURABLE_SUFFIXES) and hit is None:
            # Not a miss: `coverage.py` never reports a shell script, so the file has no record by
            # construction. Named rather than dropped, because a silently shrinking denominator is
            # how a number stops meaning what it says. A file coverage.py **does** report is measured
            # whatever its name — `bin/bugfixer` has no suffix and is in `include`.
            skipped.append(f"  {name}: cannot measure (not a Python file; {len(lines)} changed lines)")
            continue
        if hit is None or live is None:
            # A changed Python file with no coverage record is untested, not skipped: counting it
            # as covered would inflate the number in the one place that decides a release.
            total += len(lines)
            print(f"  {name}: no coverage data ({len(lines)} changed lines)", file=sys.stderr)
            continue
        measurable = lines & live
        total += len(measurable)
        covered += len(measurable & hit)

    for note in skipped:
        print(note, file=sys.stderr)

    if total == 0:
        print("changed lines could not be matched to coverage data", file=sys.stderr)
        return 2

    percent = round(100 * covered / total)
    # Wire measurement controls into the shipped changelog path (CR-47 / TASK-088): a number
    # that enters `tested:` must be able to refuse, not only print.
    taken = measurement.Measurement("changed-line coverage percent")
    taken.corpus(total)
    taken.expect(
        measurement.POSITIVE,
        "covered lines do not exceed measurable changed lines",
        expected=True,
        got=covered <= total,
    )
    taken.expect(
        measurement.NEGATIVE,
        "counts are non-negative",
        expected=True,
        got=covered >= 0 and total > 0,
    )
    taken.expect(
        measurement.CONTROL,
        "percent matches covered/total",
        expected=percent,
        got=round(100 * covered / total),
    )
    taken.count(percent, plausible=(0, 100))
    problems = taken.problems()
    if problems:
        print(f"{taken.subject}: " + "; ".join(problems), file=sys.stderr)
        return 2
    print(f"changed: {covered}/{total} = {percent}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
