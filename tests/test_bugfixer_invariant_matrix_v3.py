"""The invariant matrix is complete in both directions (DoD-13).

A matrix that only lists what is covered is a claim; a matrix that also fails when a new test
appears unnamed is a gate. Both directions are checked here:

* every invariant of §13 names its tests, or says in one line why no test can hold it;
* every test in the suite is named by an invariant or by the task requirement it belongs to —
  so a new test that protects nothing is visible the moment it is added.

The matrix itself lives in ``references/invariant-matrix.json`` because the plugin must be
testable in a clone that has never seen the spec. The spec's wording inside it is guarded
against drift by ``tests/test_bugfixer_spec_fixture.py`` in the parent repository.
"""

from __future__ import annotations

import ast
import json

import bugfixer_helpers as helpers

MATRIX = helpers.SKILL_DIR / "references" / "invariant-matrix.json"
TESTS = helpers.SKILL_DIR / "tests"


def _matrix() -> dict[str, object]:
    """The matrix as a mapping.

    Returns:
        Parsed matrix.

    Raises:
        AssertionError: When the matrix is missing — absence would make every check vacuous.
    """
    assert MATRIX.is_file(), f"the matrix is missing: {MATRIX}"
    return json.loads(MATRIX.read_text(encoding="utf-8"))


def _suite() -> dict[str, str]:
    """Every test in the plugin's suite.

    Returns:
        ``stem::name`` mapped to the module file name.
    """
    found: dict[str, str] = {}
    for path in sorted(TESTS.glob("test_bugfixer_*.py")):
        stem = path.name[len("test_bugfixer_") : -len(".py")]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                found[f"{stem}::{node.name}"] = path.name
    return found


def test_the_matrix_holds_every_invariant_in_the_spec() -> None:
    """§13 has 63 entries: 1–57 plus 17a, 17b, 27a–27c and 45a.

    The set is asserted rather than derived so that a spec edit which adds, drops or renumbers an
    invariant forces this file to be revisited. Invariant 52 arrived on 2026-11-29 (TASK-086 ST-20):
    the gate classifies a call by its payload, not by the tool's name. Invariant 53 arrived the same
    night (ST-21): phase 4 traces only secrets and the project boundary. Invariant 54 arrived with
    ST-23: a `DONE`/`PARTIAL` status is refused unless the journal reached phase 5. Invariant 55
    arrived with O-3: privilege escalation is refused by the gate, which it had never done —
    measured, `sudo pytest` was allowed while §15 claimed otherwise.

    Read from §13 itself, not from memory: an invented id (`45b`) was in this set for one run, and the
    assertion caught it.
    """
    invariants = _matrix()["invariants"]
    assert isinstance(invariants, dict)
    expected = {str(n) for n in range(1, 58)} | {"17a", "17b", "27a", "27b", "27c", "45a"}
    assert set(invariants) == expected, (
        f"the matrix and §13 disagree: missing {sorted(expected - set(invariants))}, "
        f"extra {sorted(set(invariants) - expected)}"
    )


def test_every_invariant_names_a_test_or_says_why_it_cannot() -> None:
    """An invariant with neither is the gap this matrix exists to make visible."""
    bare = [
        key
        for key, entry in _matrix()["invariants"].items()
        if not entry.get("tests") and not entry.get("unautomated")
    ]
    assert not bare, f"invariants with no test and no reason: {bare}"


def test_an_unautomated_invariant_carries_a_reason() -> None:
    """'Not automated' is an argument with a section behind it, never a shrug."""
    vague = [
        key
        for key, entry in _matrix()["invariants"].items()
        if entry.get("unautomated") and len(entry["unautomated"]) < 40
    ]
    assert not vague, f"too terse to be a reason: {vague}"


def test_every_named_test_exists() -> None:
    """A matrix pointing at a renamed test would keep claiming coverage after it vanished."""
    suite = _suite()
    missing = [
        (key, node)
        for key, entry in _matrix()["invariants"].items()
        for node in entry.get("tests", [])
        if node not in suite
    ]
    for requirement, entry in _matrix()["support"].items():
        missing += [(requirement, node) for node in entry["tests"] if node not in suite]
    assert not missing, f"the matrix names tests that do not exist: {missing}"


def test_every_test_in_the_suite_is_named() -> None:
    """The other direction: an unnamed test is work nobody has said the purpose of."""
    matrix = _matrix()
    named: set[str] = set()
    for entry in matrix["invariants"].values():
        named.update(entry.get("tests", []))
    for entry in matrix["support"].values():
        named.update(entry["tests"])
    unnamed = sorted(set(_suite()) - named)
    assert not unnamed, f"tests named by no invariant and no requirement: {unnamed}"


def test_no_test_is_named_twice() -> None:
    """Two owners for one test means neither owner knows what breaks when it fails."""
    matrix = _matrix()
    seen: dict[str, str] = {}
    clashes: list[str] = []
    for key, entry in matrix["invariants"].items():
        for node in entry.get("tests", []):
            if node in seen:
                clashes.append(f"{node}: invariant {seen[node]} and {key}")
            seen[node] = key
    for requirement, entry in matrix["support"].items():
        for node in entry["tests"]:
            if node in seen:
                clashes.append(f"{node}: {seen[node]} and {requirement}")
            seen[node] = requirement
    assert not clashes, f"tests with two owners: {clashes}"


def test_task_092_ownership_is_explicit_and_unique() -> None:
    """TASK-092 ownership stays auditable after its one-off matrix probe is removed."""
    expected = {
        "limit_reached_phase5_v3::test_denied_limit_reached_write_leaves_journal_phase_unchanged": "3",
        "whole_file_read_v3::test_whole_file_read_of_large_file_is_refused_naming_bugfixer_read": "56",
        "mirror_v3::test_discovery_prefers_mirror_main_when_present": "57",
        "mirror_v3::test_write_to_user_file_refused_when_mirror_exists": "57",
        "mirror_v3::test_advance_2_to_3_on_mirror_main_refuses_when_user_file_changed": "57",
        "mirror_v3::test_remirror_preserves_live_main_findings": "TASK-092",
        "mirror_v3::test_subtask_path_for_id_does_not_confuse_st1_with_st10": "TASK-092",
        "mirror_v3::test_brief_report_cli_publishes_pointer": "TASK-092",
        "mirror_v3::test_write_back_without_full_report_fails_before_user_file_write": "TASK-092",
        "mirror_v3::test_brief_report_is_required_before_next_subtask_can_be_published": "TASK-092",
        "refusal_quotes_v3::test_rule_quotes_use_semantically_owned_invariant_numbers": "TASK-092",
        "st092_live_smoke_v3::test_st092_live_smoke_probe_writes_cost_log": "TASK-092",
    }
    matrix = _matrix()
    actual: dict[str, str] = {}
    for invariant, entry in matrix["invariants"].items():
        for test_name in entry.get("tests", []):
            actual[test_name] = invariant
    for requirement, entry in matrix["support"].items():
        owner = "TASK-092" if requirement.startswith("TASK-092 ") else requirement
        for test_name in entry["tests"]:
            actual[test_name] = owner

    assert {name: actual.get(name) for name in expected} == expected


def test_the_matrix_says_what_it_is_for() -> None:
    """A generated file with no explanation is one nobody regenerates correctly."""
    about = _matrix()["about"]
    assert "§13" in about and "DoD-13" in about, f"the matrix does not explain itself: {about}"
