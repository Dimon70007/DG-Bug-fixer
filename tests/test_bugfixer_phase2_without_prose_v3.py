"""ST-6: the table can say where the run is, and phase 2 stops reading the prose (TASK-089).

Four answers, each with the tests it owes (ST-6 §"Definition of Done" items 3-6):

* **Q1** — `🔄` means "this run is on this row", it is one code point so both parsers see it, and the set of
  six is written once. Two `🔄` rows are a refusal, not a first-wins.
* **Q2** — the agent writes the marker; the journal's `subtask` field stays a visit count; a disagreement
  between the table and the journal is refused instead of reconciled silently.
* **Q3** — the phase-2 filter is a rule over line classes the record format defines, so a record's heading and
  its `Outcome` cannot fall outside it, and adding a marker to the gate adds it to the filter.
* **Q4** — an inline ledger is read whole, an all-closed table refuses, and an unreadable sub-file refuses
  **before** the filter, because an empty fragment answers `ALREADY_TRIED` with "no attempt yet".

The control that must never be relaxed (§"Boundary"): `ALREADY_TRIED` decides the same on the filtered and the
whole text. A cheap phase 2 that remembers less is the defect this file exists to prevent.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Final

import pytest

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
GATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate.py"
STATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate_state.py"
JOURNAL: Final[Path] = ROOT / "hooks" / "bugfixer_journal.py"

MAIN: Final[str] = (
    "# TASK-700 — the run says where it is\n\n"
    "## Task\n\nThe cache returns a stale value after an overwrite.\n\n"
    "## Phase 1 results\n\nFAILING TEST: pytest tests/test_a.py -> 1 failed\n\n"
    "## Subtasks\n\n| # | Subtask | File | Status |\n|---|---|---|---|\n"
    "| ST-1 | route the read | [`ST-1.md`](TASK-700/ST-1.md) | {st1} |\n"
    "| ST-2 | probe the second caller | [`ST-2.md`](TASK-700/ST-2.md) | {st2} |\n\n"
    "## Report\n\n_Written when the run ends._\n"
)

RECORD: Final[str] = (
    "# {subtask} — {title}\n\n"
    "### H{n} — the second writer touches a shared key\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | {n} |\n| Status | derived |\n| Proposed | F{n} |\n| Origin | logs |\n"
    "| Mechanism | the writers share a namespace |\n"
    "| Prediction | duplicates only inside one tick |\n"
    "| Discriminator | a per-writer key removes them |\n\n"
    "#### Records\n- F{n} → REFUTED — absent on this path\n\n"
    "### F{n} — probe of the shared key namespace\n"
    "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H{n} |\n| Responds to | F{n} |\n"
    "| Iteration | 1 |\n| Outcome | REFUTED |\n\n"
    "| Test | What it checks | Metric | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| `test_{n}` | the second writer leaves the key | `duplicates` | 4 | 4 | 0 | no change |\n\n"
    "FAILING TEST: pytest tests/test_service.py::test_{n} -> failed\n"
    "BASELINE: 1652/1654, red: tests/test_service.py\n"
    "ФАКТ (RED): pytest tests/test_service.py -> 1 failed\n"
    "ФАКТ (логи): the mechanism is absent on this path.\n"
    "ФАКТ (GREEN): pytest tests/test_service.py -> 1654 passed\n"
    "ФАКТ (дельта): duplicates 4 -> 4, p95_ms 120 -> 121\n"
    "ФАКТ (регрессия): tests/test_old.py::test_x -> failed\n"
    "Bug: stable\n"
    "Revert: app/service.py\n"
    "Secrets scan: clean\n"
    "Corner cases: none — the target test is the whole path\n"
    "Working on: H{n}\n"
    "Merge: none — the predictions differ on which caller writes\n"
    "NEW INFORMATION: the duplicates come from a different caller than the staleness.\n"
    "Attempt {n} consumed\n\n"
    "## Working notes\nCandidate fixes considered and rejected, and prior art worth reading.\n"
)


def _load(name: str, path: Path):
    """Import a hook module by path, the way the hook runner does.

    Args:
        name: Module name to register.
        path: File to import.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    """The gate module under test."""
    return _load("bugfixer_gate_st6", GATE)


@pytest.fixture(scope="module")
def machine():
    """The state-machine module under test."""
    return _load("bugfixer_state_st6", STATE)


@pytest.fixture(scope="module")
def journal():
    """The journal module under test."""
    return _load("bugfixer_journal_st6", JOURNAL)


def _ledger(
    root: Path,
    *,
    st1: str = "🔄 in work",
    st2: str = "⬜ open",
    sub1: str | None = None,
    sub2: str | None = None,
) -> Path:
    """Write a two-subtask ledger in the four-part shape.

    Args:
        root: Temporary directory.
        st1: Status cell of `ST-1`.
        st2: Status cell of `ST-2`.
        sub1: Contents of `ST-1.md`, or ``None`` for a default record.
        sub2: Contents of `ST-2.md`, or ``None`` for a default record.

    Returns:
        The main task path.
    """
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700-position.md"
    ledger.write_text(MAIN.format(st1=st1, st2=st2), encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    (subs / "ST-1.md").write_text(
        sub1 if sub1 is not None else RECORD.format(subtask="ST-1", title="route", n=1),
        encoding="utf-8",
    )
    (subs / "ST-2.md").write_text(
        sub2 if sub2 is not None else RECORD.format(subtask="ST-2", title="probe", n=2),
        encoding="utf-8",
    )
    return ledger


# --- Q1: the marker -----------------------------------------------------------


def test_the_marker_set_has_six_markers_and_they_do_not_overlap() -> None:
    """One marker set, six markers, and `🔄` is open — the set cannot disagree with itself."""
    gate = _load("bugfixer_gate_st6_set", GATE)
    assert gate.SUBTASK_MARKERS == {"✅", "⚠️", "⬜", "🔄", "⏭", "❌"}
    assert "🔄" not in gate.CLOSED_SUBTASK_MARKERS
    assert gate.CLOSED_SUBTASK_MARKERS == {"✅", "⏭", "❌"}


def test_the_two_parsers_agree_on_every_marker(gate) -> None:
    """The gate keeps a token and the loader keeps one code point; every marker must survive both."""
    from bugfixer import ledger_texts as texts_module

    markers = ("✅", "⚠️", "⬜", "🔄", "⏭", "❌")
    rows = "".join(
        f"| ST-{index} | row {index} | [`ST-{index}.md`](TASK-700/ST-{index}.md) | {marker} text |\n"
        for index, marker in enumerate(markers, start=1)
    )
    table = "| # | Subtask | File | Status |\n|---|---|---|---|\n" + rows
    parsed = {row.id: row.marker for row in gate.parse_subtasks(table)}
    ordered = texts_module.subtask_order(table)
    for index, marker in enumerate(markers, start=1):
        subtask = f"ST-{index}"
        assert parsed.get(subtask) == marker, f"the gate did not read {marker} at {subtask}"
        assert subtask in ordered, (
            f"the loader dropped {marker} at {subtask}: the table's two parsers disagree, so a row "
            "written with this marker is invisible to one of them"
        )


def test_a_warned_rows_file_is_the_active_one(gate, tmp_path: Path) -> None:
    """`⚠️` is the marker the parser already dropped; a table open only at `⚠️` must resolve."""
    ledger = _ledger(tmp_path, st1="⚠️ no progress in 5 visits", st2="✅ done")
    texts = gate.ledger_texts(ledger)
    assert texts.active == "ST-1"
    assert texts.all_closed is False
    assert texts.require_active().label == "ST-1.md"


def test_the_in_work_row_wins_over_the_first_queued_row(gate, tmp_path: Path) -> None:
    """The run says where it is: a `🔄` row below a `⬜` row is the active one, not the top of the queue."""
    ledger = _ledger(tmp_path, st1="⬜ open", st2="🔄 in work")
    texts = gate.ledger_texts(ledger)
    assert texts.active == "ST-2"


def test_two_in_work_rows_are_refused_naming_the_table(gate, tmp_path: Path) -> None:
    """A pointer that can point twice is not a pointer."""
    ledger = _ledger(tmp_path, st1="🔄 in work", st2="🔄 in work")
    texts = gate.ledger_texts(ledger)
    with pytest.raises(gate.AmbiguousSubtaskError) as refusal:
        texts.require_active()
    assert "TASK-700-position.md" in str(refusal.value)
    assert "ST-1" in str(refusal.value) and "ST-2" in str(refusal.value)


def test_a_ledger_with_no_in_work_row_still_resolves_the_first_open_one(gate, tmp_path: Path) -> None:
    """The 133 existing ledgers carry no `🔄`: the resolver must fall back, not fail (§"does not do")."""
    ledger = _ledger(tmp_path, st1="⬜ open", st2="⬜ open")
    texts = gate.ledger_texts(ledger)
    assert texts.active == "ST-1"


# --- Q2: who moves it ---------------------------------------------------------


def test_the_journal_subtask_field_is_a_visit_count_not_a_pointer(journal) -> None:
    """The journal answers "how many visits", so it cannot be a second answer to "where is the run"."""
    events = [
        {"event": "advance", "to": 3, "subtask": "ST-6"},
        {"event": "advance", "to": 3, "subtask": "ST-6"},
        {"event": "advance", "to": 4, "subtask": "ST-6"},
    ]
    assert journal.entries_into(events, "ST-6") == 2
    assert journal.entries_into(events, "ST-1") == 0


def test_a_table_that_disagrees_with_the_journal_is_refused(gate, machine, tmp_path: Path) -> None:
    """Two answers to "where is the run" is the drift; the disagreement is printed, not reconciled."""
    import bugfixer_journal as journal_module

    ledger = _ledger(tmp_path, st1="🔄 in work", st2="⬜ open")
    journal_module.append_event(
        ledger, event="advance", why="entered ST-2", **{"from": 2, "to": 3, "edge": "ALREADY_TRIED", "subtask": "ST-2"}
    )
    texts = gate.ledger_texts(ledger)
    disagreement = machine.subtask_disagreement(ledger, texts)
    assert disagreement is not None
    assert "ST-1" in disagreement and "ST-2" in disagreement


def test_an_agreeing_journal_is_not_refused(gate, machine, tmp_path: Path) -> None:
    """The control: the same ledger passes when the journal names the row the table does."""
    import bugfixer_journal as journal_module

    ledger = _ledger(tmp_path, st1="🔄 in work", st2="⬜ open")
    journal_module.append_event(
        ledger, event="advance", why="entered ST-1", **{"from": 2, "to": 3, "edge": "ALREADY_TRIED", "subtask": "ST-1"}
    )
    texts = gate.ledger_texts(ledger)
    assert machine.subtask_disagreement(ledger, texts) is None


# --- Q3: the filter ----------------------------------------------------------


def test_the_filter_keeps_the_record_heading_and_its_outcome(gate, tmp_path: Path) -> None:
    """A record without its heading is not a record — the defect measured while writing the spec."""
    ledger = _ledger(tmp_path)
    texts = gate.ledger_texts(ledger)
    filtered = gate.distill_phase2(texts)
    assert "### F1 —" in filtered
    assert "| Outcome | REFUTED |" in filtered
    assert "Candidate fixes considered" not in filtered


def test_already_tried_decides_the_same_on_the_filtered_and_the_whole_text(
    gate, machine, tmp_path: Path
) -> None:
    """**The acceptance test.** A cheap phase 2 that remembers less is the defect, not the saving."""
    ledger = _ledger(tmp_path)
    texts = gate.ledger_texts(ledger)
    whole = "\n\n".join(fragment.text for fragment in texts.texts())
    filtered = gate.distill_phase2(texts)
    assert (machine.attempt_count(filtered), machine.verdict_of_last_probe(filtered)) == (
        machine.attempt_count(whole),
        machine.verdict_of_last_probe(whole),
    )
    assert machine.attempt_count(whole) == 2, "the fixture must carry attempts, or the check is 0 == 0"


def test_the_filter_keeps_every_answer_phase_2_needs(gate, machine, tmp_path: Path) -> None:
    """Phase 2 leaves the table to `FIRST_GUESS`, so the hypotheses must survive too.

    **The results table does not, and this assertion changed on purpose.** The first version asserted that the
    phase-2 filter kept it, reasoning that "the same phase has to leave the table able to answer `PROVEN`
    afterwards". Measurement of what phase 2 actually decides contradicts that: `PROVEN` runs in **phase 5**, and
    phase 5 has its own plan that keeps the table whole. Keeping the table in a phase-2 read bought nothing and
    cost the rows' tokens — `probes/st7_phase2_hypotheses.py` measures 19-20% against the full record format with
    every phase-2 answer identical.
    """
    ledger = _ledger(tmp_path)
    texts = gate.ledger_texts(ledger)
    whole = "\n\n".join(fragment.text for fragment in texts.texts())
    filtered = gate.distill_phase2(texts)
    assert list(gate.parse_hypotheses(filtered)) == list(gate.parse_hypotheses(whole))
    assert [record.id for record in gate.parse_records(filtered)] == [
        record.id for record in gate.parse_records(whole)
    ]
    assert machine.verdict_of_last_probe(filtered) == machine.verdict_of_last_probe(whole)
    assert machine.attempt_count(filtered) == machine.attempt_count(whole)
    assert machine.results_table_present(filtered) is False, (
        "phase 2 does not read the results table; if it started to, this assertion would be the place to notice"
    )
    # And the table is still there where it is needed: the phase-5 plan keeps the record blocks whole.
    assert machine.results_table_present(gate.distill_phase5(texts)) is True

def test_the_filter_is_a_rule_over_the_gate_markers(gate) -> None:
    """A marker the code enforces is a class in the filter, or the filter is a tuned regex again."""
    names = {name for name, _pattern in gate.phase2_line_classes()}
    for expected in gate.literal_marker_names():
        assert expected in names
    # The markers the edges read, by the names this file's fixture proves are real: the filter must keep the
    # line `guard_already_tried` counts and the one `guard_proven` requires.
    assert "attempt" in names
    assert "fact green" in names and "fact logs" in names and "fact red" in names
    assert gate.phase2_line_classes(), "the filter must declare at least one class"


def test_a_class_that_keeps_nothing_is_not_declared(gate, tmp_path: Path) -> None:
    """Measured: a declared class that matches no line is decoration, and it hides the next real gap.

    The fixture is a **full** record — every marker the format defines, a hypothesis, a probe, a results
    table — because a class can only be shown to be real on a record that carries it. Measured on a thin
    fixture the check was vacuous in the other direction: eighteen classes "kept nothing" and the test said so.
    """
    ledger = _ledger(tmp_path)
    texts = gate.ledger_texts(ledger)
    body = "\n".join(fragment.text for fragment in texts.subfiles)
    unused = [name for name, pattern in gate.phase2_line_classes() if not pattern.search(body)]
    assert unused == [], f"classes that kept nothing on the fixture: {unused}"


# --- Q4: the fallback --------------------------------------------------------


def test_an_inline_ledger_is_read_whole_and_still_decides(machine, tmp_path: Path) -> None:
    """No sub-files: the whole text is the read, and the decision works because nothing was filtered."""
    ledger = tmp_path / "TASK-701-inline.md"
    ledger.write_text(
        "# TASK-701 — inline\n\n## Task\n\nstale cache\n\n## Report\n\n"
        + RECORD.format(subtask="", title="", n=1).split("\n", 1)[1],
        encoding="utf-8",
    )
    gate = _load("bugfixer_gate_st6_inline", GATE)
    texts = gate.ledger_texts(ledger)
    assert texts.is_split is False
    assert machine.attempt_count(texts) == 1
    assert machine.verdict_of_last_probe(texts) == "REFUTED"


def test_an_all_closed_table_refuses_instead_of_reading_nothing(gate, tmp_path: Path) -> None:
    """A finished task is legitimate; "nothing open" must not become "nothing to do"."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="⏭ ST-1 closed the task")
    texts = gate.ledger_texts(ledger)
    assert texts.all_closed is True
    with pytest.raises(gate.NoOpenSubtaskError):
        texts.require_active()
    with pytest.raises(gate.NoOpenSubtaskError):
        gate.distill_phase2(texts)


def test_an_unreadable_sub_file_refuses_before_the_filter(gate, tmp_path: Path) -> None:
    """An empty fragment answers `ALREADY_TRIED` with "no attempt yet" — the refusal must come first."""
    ledger = _ledger(tmp_path, sub1="", sub2="")
    sub1 = tmp_path / "tasks" / "TASK-700" / "ST-1.md"
    sub1.write_text(RECORD.format(subtask="ST-1", title="route", n=1), encoding="utf-8")
    os.chmod(sub1, 0o000)
    try:
        texts = gate.ledger_texts(ledger)
        with pytest.raises(gate.UnreadableSubtaskError) as refusal:
            gate.distill_phase2(texts)
    finally:
        os.chmod(sub1, 0o600)
    assert "ST-1.md" in str(refusal.value), "the refusal must name the file it could not read"
