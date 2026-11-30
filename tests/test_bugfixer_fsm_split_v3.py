"""The eight edges on a **split** ledger (TASK-089 ST-5, DoD 10).

`test_bugfixer_fsm.py` builds every ledger as one text. It is green today and will stay green after
the split, because a single text always satisfies the readers — that is exactly the trap: a real
split ledger could be stuck in phase 2 with the whole unit suite passing.

So each edge gets a ledger shaped the way §5.3a says it is written: the four parts in the main file,
the records in `tasks/TASK-<n>/ST-<k>.md`. An edge passes when it finds its marker where the shape
puts it, and refuses — naming the file — when it does not.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

import bugfixer_helpers as helpers

_GATE = helpers.HOOKS / "bugfixer_gate.py"
_STATE = helpers.HOOKS / "bugfixer_gate_state.py"

def _ensure_mirror(ledger: Path) -> None:
    """TASK-091 ST-3: split ledgers must be mirrored before leaving phase 1."""
    import sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    lib = root / "lib"
    if str(lib) not in sys.path:
        sys.path.insert(0, str(lib))
    from bugfixer import mirror as mirror_module

    project = ledger.parent
    if (project / "bug-fixer.project.md").is_file():
        mirror_module.build_mirror(ledger, project=project)



MAIN = (
    "## Task\n\n"
    "The cache returns a stale value after an overwrite.\n\n"
    "## Clarifications\n"
    "Q: On which input does it reproduce?  A: overwrite then read\n"
    "Q: What is correct behaviour?  A: read returns the new value\n"
    "Q: Which test proves it?  A: test_service.py\n\n"
    "## Subtasks\n\n"
    "| # | Subtask | File | Status |\n"
    "|---|---|---|---|\n"
    "| ST-1 | route the stale read | [`ST-1.md`](TASK-700/ST-1.md) | {st1} |\n"
    "| ST-2 | probe the second caller | [`ST-2.md`](TASK-700/ST-2.md) | {st2} |\n"
)

PHASE1 = (
    "FAILING TEST: pytest tests/test_service.py -> 1 failed\n"
    "BASELINE: 1/2, red: tests/test_service.py\n"
)

ROUTE_H0 = (
    "### F2 — route\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | route |\n| Scope | task |\n| Responds to | F1 |\n| Supersedes | — |\n"
    "| Iteration | 1 |\n| Outcome | ROUTED |\n\n"
    "### H0 — the cache key omits the writer\n"
    "| Field | Value |\n|---|---|\n"
    "| Rank | 1 |\n| Status | derived |\n| Proposed | F2 |\n| Origin | description |\n"
    "| Mechanism | writer B overwrites key A |\n"
    "| Prediction | isolating keys removes both symptoms |\n"
    "| Discriminator | — |\n\n"
    "#### Records\n- F2 → PROPOSED\n\n"
    "Working on: H0\n"
)

PROVEN_FACTS = (
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_service | stale | hits | 7 | 0 | 0 | fixed |\n"
    "\n"
    "FAILING TEST: pytest tests/test_service.py -> failed\n"
    "FAILING TEST: pytest tests/test_service_dup.py -> failed\n"
    "ФАКТ (RED): pytest -> 2 failed\n"
    "ФАКТ (логи): writer B no longer touches key A\n"
    "Bug: stable\n"
    "Attempt 1 consumed\n"
    "Secrets scan: clean\n"
    "ФАКТ (GREEN): pytest -> 2 passed\n"
)


def _probe(fid: str, hid: str, outcome: str, facts: str) -> str:
    """Render one `### F<n>` probe block."""
    return (
        f"### {fid} — probe {hid}\n"
        "| Field | Value |\n|---|---|\n"
        "| Kind | probe |\n"
        f"| Scope | {hid} |\n| Responds to | F2 |\n| Supersedes | — |\n| Iteration | 1 |\n"
        f"| Outcome | {outcome} |\n\n"
        f"{facts}"
    )


def _verdict(route: str, fid: str, verdict: str) -> str:
    """Append a verdict bullet to `H0`'s `#### Records`, which is the only source of its status."""
    return route.replace(
        "#### Records\n- F2 → PROPOSED\n",
        f"#### Records\n- F2 → PROPOSED\n- {fid} → {verdict}\n",
    )


def _load(name: str, path: Path):
    """Import a module from a file path, registering it for dataclass lookup."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    """The gate module under test."""
    return _load("bugfixer_gate_split_fsm", _GATE)


@pytest.fixture(scope="module")
def state():
    """The state-machine module under test."""
    return _load("bugfixer_gate_state_split_fsm", _STATE)


def _split(
    root: Path,
    *,
    st1: str = "⬜ open",
    st2: str = "✅ done",
    sub1: str = "",
    sub2: str = "",
    main_extra: str = "",
) -> Path:
    """Write a split ledger and return the main task path."""
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700.md"
    ledger.write_text(MAIN.format(st1=st1, st2=st2) + main_extra, encoding="utf-8")
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    (subs / "ST-1.md").write_text(sub1, encoding="utf-8")
    (subs / "ST-2.md").write_text(sub2, encoding="utf-8")
    return ledger


# --- REPRODUCED 1->2 --------------------------------------------------------


def test_reproduced_reads_the_phase_1_results_in_the_main_task(gate, state, tmp_path: Path) -> None:
    """Phase-1 results are part 2 of the four, so they stay in the main task."""
    ledger = _split(tmp_path, main_extra=PHASE1)
    refusal = state.guard_reproduced(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


def test_reproduced_refuses_and_names_the_file_it_read(gate, state, tmp_path: Path) -> None:
    """A refusal that does not say where it looked sends the agent to edit the wrong file."""
    ledger = _split(tmp_path)
    refusal = state.guard_reproduced(gate.ledger_texts(ledger), {})
    assert refusal is not None
    assert "TASK-700.md" in refusal.reason


# --- ALREADY_TRIED 2->3 -----------------------------------------------------


def test_already_tried_counts_an_attempt_in_a_closed_subtask(gate, state, tmp_path: Path) -> None:
    """An attempt paid in a finished subtask still counts: the cap is the run's, not the file's."""
    ledger = _split(
        tmp_path,
        st1="✅ done",
        st2="⬜ open",
        sub1=_probe(
            "F3",
            "H0",
            "REFUTED",
            "ФАКТ (логи): absent\nBug: stable\nRevert: a.py\nAttempt 1 consumed\n",
        ),
    )
    refusal = state.guard_already_tried(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


def test_already_tried_refuses_when_no_sub_file_holds_an_attempt(
    gate, state, tmp_path: Path
) -> None:
    """No attempt anywhere means the run must make `H0`, and the refusal says so."""
    ledger = _split(tmp_path, sub1=ROUTE_H0.replace("Working on: H0\n", ""))
    refusal = state.guard_already_tried(gate.ledger_texts(ledger), {})
    assert refusal is not None
    assert "FIRST_GUESS" in refusal.reason


# --- FIRST_GUESS 2->4 -------------------------------------------------------


def test_first_guess_finds_h0_and_its_route_record_in_a_sub_file(
    gate, state, tmp_path: Path
) -> None:
    """`H0` and the `F2` it proposes both live in the sub-file; the marker is per run."""
    ledger = _split(tmp_path, sub1=ROUTE_H0)
    texts = gate.ledger_texts(ledger)
    assert texts.active == "ST-1"
    refusal = state.guard_first_guess(texts, {})
    assert refusal is None, refusal.reason if refusal else ""


def test_first_guess_refuses_when_the_active_subtask_is_unknown(gate, state, tmp_path: Path) -> None:
    """Every row closed means no sub-file is live, and the refusal names the table."""
    ledger = _split(tmp_path, st1="✅ done", st2="⏭ skipped — not needed", sub1=ROUTE_H0)
    refusal = state.guard_first_guess(gate.ledger_texts(ledger), {})
    assert refusal is not None
    assert "no subtask row is open" in refusal.reason


# --- HYPOTHESIS_READY 3->4 --------------------------------------------------


def test_hypothesis_ready_reads_merge_and_the_new_hypothesis_in_the_sub_file(
    gate, state, tmp_path: Path
) -> None:
    """Research appends to the active subtask's file; the marker moves with it."""
    research = (
        ROUTE_H0.replace("Working on: H0\n", "")
        + "\n### H1 — the second caller shares a key\n"
        + "| Field | Value |\n|---|---|\n"
        + "| Rank | 2 |\n| Status | derived |\n| Proposed | F4 |\n| Origin | logs+search |\n"
        + "| Mechanism | caller B reuses key A |\n| Prediction | duplicates vanish |\n"
        + "| Discriminator | against H0: not the overwrite |\n\n"
        + "#### Records\n- F4 → PROPOSED\n\n"
        + "Merge: none — predictions differ\n"
        + "Working on: H1\n"
    )
    ledger = _split(tmp_path, sub1=research)
    refusal = state.guard_hypothesis_ready(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


# --- PROVEN 4->5 ------------------------------------------------------------


def test_proven_finds_all_seven_markers_in_the_active_sub_file(
    gate, state, tmp_path: Path
) -> None:
    """The edge most at risk: it reads seven markers, and every one of them moved."""
    ledger = _split(
        tmp_path,
        sub1=_verdict(ROUTE_H0, "F3", "CONFIRMED") + "\n" + _probe("F3", "H0", "CONFIRMED", PROVEN_FACTS),
    )
    refusal = state.guard_proven(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


def test_proven_ignores_a_confirmed_probe_in_the_closed_subtask(
    gate, state, tmp_path: Path
) -> None:
    """A verdict in a finished subtask is history: the run is proving the one it works on now."""
    ledger = _split(
        tmp_path,
        st1="✅ done",
        st2="⬜ open",
        sub1=_verdict(ROUTE_H0, "F3", "CONFIRMED")
        + "\n"
        + _probe("F3", "H0", "CONFIRMED", PROVEN_FACTS),
        sub2=ROUTE_H0,
    )
    refusal = state.guard_proven(gate.ledger_texts(ledger), {})
    assert refusal is not None, "a closed subtask's verdict must not prove the open one"
    assert "ST-2.md" in refusal.reason


# --- NEXT_IN_QUEUE / QUEUE_EXHAUSTED / DEEPEN_SAME ---------------------------


def test_next_in_queue_sees_the_marker_moved_to_another_sub_file(
    gate, state, tmp_path: Path
) -> None:
    """The queue is the run's, so the next hypothesis may live in a different file."""
    refuted = _verdict(ROUTE_H0, "F3", "REFUTED").replace("Working on: H0\n", "") + _probe(
        "F3",
        "H0",
        "REFUTED",
        "ФАКТ (логи): absent\nBug: stable\nRevert: a.py\nAttempt 1 consumed\n",
    )
    ledger = _split(
        tmp_path,
        st1="✅ done",
        st2="⬜ open",
        sub1=refuted,
        sub2=(
            "### H1 — the second caller shares a key\n"
            "| Field | Value |\n|---|---|\n"
            "| Rank | 2 |\n| Status | derived |\n| Proposed | F2 |\n| Origin | logs+search |\n"
            "| Mechanism | caller B reuses key A |\n| Prediction | duplicates vanish |\n"
            "| Discriminator | — |\n\n"
            "#### Records\n- F2 → PROPOSED\n\n"
            "Working on: H1\n"
        ),
    )
    refusal = state.guard_next_in_queue(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


def test_queue_exhausted_reads_new_information_from_the_probe(
    gate, state, tmp_path: Path
) -> None:
    """The refuted probe carries `NEW INFORMATION:` beside itself, in its own file."""
    refuted = _verdict(ROUTE_H0, "F3", "REFUTED").replace("Working on: H0\n", "") + _probe(
        "F3",
        "H0",
        "REFUTED",
        "ФАКТ (логи): absent\nBug: stable\nRevert: a.py\nAttempt 1 consumed\n"
        "NEW INFORMATION: invalidation works; the duplicates come from the second caller\n",
    )
    ledger = _split(tmp_path, sub1=refuted)
    refusal = state.guard_queue_exhausted(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


def test_deepen_same_reads_the_delta_and_resolution_in_the_sub_file(
    gate, state, tmp_path: Path
) -> None:
    """A partial hit is deepened in the same file, with its numbers beside it."""
    partial = (
        _verdict(ROUTE_H0, "F3", "PARTIALLY (A)").replace("Working on: H0\n", "")
        + _probe(
            "F3",
            "H0",
            "PARTIALLY (A)",
            "ФАКТ (логи): half the duplicates gone\nBug: stable\n"
            "ФАКТ (дельта): duplicates baseline 7 -> after 2, expected 0\n"
            "ФАКТ (регрессия): test_unrelated\n"
            "Resolution: duplicates first, latency second\n"
            "NEW INFORMATION: the second caller keeps a reference\n",
        )
        + "\nWorking on: H0\n"
    )
    ledger = _split(tmp_path, sub1=partial)
    refusal = state.guard_deepen_same(gate.ledger_texts(ledger), {})
    assert refusal is None, refusal.reason if refusal else ""


# --- the CLI end of an edge -------------------------------------------------


def test_advance_on_a_split_ledger_moves_the_phase(gate, state, tmp_path: Path) -> None:
    """`advance` builds the same texts the guards read; a mismatch here is the stuck-in-2 defect."""
    ledger = _split(tmp_path, main_extra=PHASE1)
    helpers.set_phase(ledger, 1)
    _ensure_mirror(ledger)
    moved, refusal = state.advance(
        ledger, 2, evidence="failing test plus baseline", edge="REPRODUCED"
    )
    assert refusal is None, refusal.reason if refusal else ""
    assert moved is not None and moved["phase"] == 2
