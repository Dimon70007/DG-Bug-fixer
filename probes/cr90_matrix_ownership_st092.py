#!/usr/bin/env python3
"""Give the TASK-092 tests an owner in the invariant matrix.

Never hand-edit ``references/invariant-matrix.json`` — run this probe.

    python3 probes/cr90_matrix_ownership_st092.py --dry-run
    python3 probes/cr90_matrix_ownership_st092.py
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

from bugfixer import measurement  # noqa: E402
from bugfixer.measurement import CONTROL, NEGATIVE, POSITIVE  # noqa: E402

MATRIX: Final[Path] = ROOT / "references" / "invariant-matrix.json"
TESTS: Final[Path] = ROOT / "tests"

ENTRY: Final[str] = (
    "TASK-092 (remediations: LIMIT_REACHED atomicity, safe remirror, "
    "enforce mirror ledger, quote integrity, mirror edges, live smoke)"
)

NEW_INVARIANTS: Final[dict[str, str]] = {
    "56": (
        "**A large file is read by range, not whole.** A Read tool call that names a "
        "file of more than 400 lines and carries neither `offset` nor `limit` → `deny` "
        "with `verdict_of: whole-file-read`, naming `bugfixer read` or a ranged Read. "
        "Not a token ceiling: 400 is the first adopted N from TASK-091. Shell `cat`/`sed` "
        "whole-file reads are out of scope for this invariant"
    ),
    "57": (
        "**After mirror, the run's ledger is under `.dg_bug_fixer`.** When "
        "`.dg_bug_fixer/tasks/<id>/main.md` exists for a user task file, discovery prefers "
        "that mirror, and a Write/StrReplace into the user task file → `deny` with "
        "`verdict_of: mirrored-user-file`. The Fix is `bugfixer mirror … --brief-report`. "
        "Phases 1–5 write only under the mirror"
    ),
}

OWNERS: Final[dict[str, str]] = {
    "limit_reached_phase5_v3::test_denied_limit_reached_write_leaves_journal_phase_unchanged": "3",
    "mirror_v3::test_remirror_preserves_live_main_findings": ENTRY,
    "mirror_v3::test_discovery_prefers_mirror_main_when_present": "57",
    "mirror_v3::test_write_to_user_file_refused_when_mirror_exists": "57",
    "mirror_v3::test_advance_2_to_3_on_mirror_main_refuses_when_user_file_changed": "57",
    "mirror_v3::test_subtask_path_for_id_does_not_confuse_st1_with_st10": ENTRY,
    "refusal_quotes_v3::test_rule_quotes_use_semantically_owned_invariant_numbers": ENTRY,
    "st092_live_smoke_v3::test_st092_live_smoke_probe_writes_cost_log": ENTRY,
}


def _suite() -> set[str]:
    """Every test in the plugin's suite, spelled the way the matrix spells it."""
    found: set[str] = set()
    for path in sorted(TESTS.glob("test_bugfixer_*.py")):
        stem = path.name[len("test_bugfixer_") : -len(".py")]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found |= {
            f"{stem}::{node.name}"
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        }
    if not found:
        raise measurement.Unmeasurable(f"no tests found under {TESTS}")
    return found


def main(argv: list[str] | None = None) -> int:
    """Add the owners, with controls, and write only when the controls hold."""
    parser = argparse.ArgumentParser(description="give the TASK-092 tests an owner")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args(argv)

    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    for number, text in NEW_INVARIANTS.items():
        row = matrix["invariants"].setdefault(number, {"text": text, "tests": []})
        row["text"] = text
        row.setdefault("tests", [])

    support = matrix.setdefault("support", {})
    if ENTRY not in support:
        support[ENTRY] = {"tests": []}

    rows = {**matrix["invariants"], **support}
    absent = sorted({row for row in OWNERS.values() if row not in rows})
    if absent:
        print(f"rows not in the matrix: {absent}")
        return 2

    suite = _suite()
    unknown = sorted(node for node in OWNERS if node not in suite)

    placed: list[str] = []
    for node, row_name in OWNERS.items():
        if node in suite and node not in rows[row_name].setdefault("tests", []):
            rows[row_name]["tests"].append(node)
            placed.append(f"{node} -> {row_name}")

    owners: dict[str, list[str]] = {}
    for row_name, row in rows.items():
        for node in row.get("tests", []):
            owners.setdefault(node, []).append(row_name)
    doubled = {node: names for node, names in owners.items() if len(names) > 1}

    taken = measurement.Measurement("the matrix owns every TASK-092 test, once each")
    taken.corpus(len(OWNERS))
    taken.expect(
        POSITIVE,
        "every test this sub-task wrote exists in its module",
        expected=[],
        got=unknown,
    )
    taken.expect(
        NEGATIVE,
        "a name the module does not have is refused rather than added",
        expected=False,
        got="st092_live_smoke_v3::test_a_test_that_does_not_exist" in suite,
    )
    taken.expect(CONTROL, "no test is owned by two rows", expected={}, got=doubled)
    taken.count(
        sum(1 for node in OWNERS if node in owners), plausible=(len(OWNERS), len(OWNERS))
    )

    print(f"names to place  : {len(OWNERS)}")
    for entry in placed:
        print(f"  + {entry}")
    print()

    if options.dry_run:
        print("dry run: nothing written")
        return taken.finish()
    if unknown or doubled:
        print("controls failed: refusing to write the matrix")
        return taken.finish()
    MATRIX.write_text(json.dumps(matrix, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"written: {MATRIX}")
    return taken.finish()


if __name__ == "__main__":
    raise SystemExit(main())
