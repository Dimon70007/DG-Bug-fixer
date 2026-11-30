"""`bugfixer read <ledger> phase2` — the filter the agent can actually call (TASK-089 ST-6, follow-up).

ST-6 shipped the phase-2 filter as a tested library function with no caller: the gate decides tool calls and
does not read a ledger *for* the agent, so nothing invoked it and the 39-40% never reached a run
(`tasks/TASK-089/ST-6-phase2-without-prose.md`, §"What the 39-40% is"). The operator's instruction of
2026-11-30 03:36: *«если мы еще не включили этот фильтр для фазы 2, включай»*.

The verb prints the reduced text, so the agent reads one thing instead of every sub-file. What it must not do:

* drop a record's heading or its field table — the filter is a rule over the record format;
* hide a refusal: an unreadable sub-file, an all-closed table and two `🔄` rows are refusals, not empty output;
* decide differently from the whole text — the acceptance test from ST-6 holds word for word.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
ENTRY: Final[Path] = ROOT / "bin" / "bugfixer"
GATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate.py"
STATE: Final[Path] = ROOT / "hooks" / "bugfixer_gate_state.py"

MAIN: Final[str] = (
    "# TASK-700 — the filter has a caller\n\n"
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
    "ФАКТ (логи): the mechanism is absent on this path.\n"
    "Bug: stable\n"
    "Attempt {n} consumed\n\n"
    "## Working notes\nCandidate fixes considered and rejected, and prior art worth reading.\n"
)


def _load(name: str, path: Path):
    """Import a module from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _ledger(
    root: Path,
    *,
    st1: str = "🔄 in work",
    st2: str = "⬜ open",
    sub1: str | None = None,
    sub2: str | None = None,
) -> Path:
    """Write a two-subtask ledger in the four-part shape."""
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "TASK-700-read.md"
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


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the entry point."""
    return subprocess.run(
        [sys.executable, str(ENTRY), *args], text=True, capture_output=True, check=False
    )


def test_the_verb_prints_the_reduced_text_and_not_the_prose(tmp_path: Path) -> None:
    """The point of the verb: the agent reads one output instead of every sub-file."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase2")
    assert result.returncode == 0, result.stderr
    assert "### F1 —" in result.stdout, "a record without its heading is not a record"
    assert "| Outcome | REFUTED |" in result.stdout
    assert "Candidate fixes considered" not in result.stdout, "the prose must be gone"
    # Silence on stderr is asserted **as a refusal would break it**, not as a byte-for-byte emptiness: an
    # instrument that wraps the run (coverage) writes its own warning to stderr, and a test that forbids any byte
    # there fails on the instrument rather than on the verb — measured, twice (`test_the_cli_is_clean_on_a_setup_fact`
    # has the same shape and the same false failure). What matters is that the verb said nothing alarming.
    assert "bugfixer read:" not in result.stderr


def test_the_verb_is_cheaper_than_the_whole_ledger(tmp_path: Path) -> None:
    """Measured on the output, not asserted about the code: fewer characters than every file concatenated."""
    ledger = _ledger(tmp_path)
    folder = tmp_path / "tasks" / "TASK-700"
    whole = ledger.read_text(encoding="utf-8") + "".join(
        path.read_text(encoding="utf-8") for path in sorted(folder.glob("ST-*.md"))
    )
    result = _cli("read", str(ledger), "phase2")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) < len(whole), (
        f"the filtered read is {len(result.stdout)} chars against {len(whole)} whole — it saved nothing"
    )


def test_the_verb_decides_the_same_as_the_whole_text(tmp_path: Path) -> None:
    """The acceptance test from ST-6, applied to what the verb actually prints."""
    ledger = _ledger(tmp_path)
    gate = _load("bugfixer_gate_read", GATE)
    state = _load("bugfixer_state_read", STATE)
    texts = gate.ledger_texts(ledger)
    whole = "\n\n".join(fragment.text for fragment in texts.texts())
    printed = _cli("read", str(ledger), "phase2").stdout
    assert (state.attempt_count(printed), state.verdict_of_last_probe(printed)) == (
        state.attempt_count(whole),
        state.verdict_of_last_probe(whole),
    )
    assert state.attempt_count(printed) == 2, "the fixture must carry attempts, or the check is 0 == 0"


def test_an_inline_ledger_is_printed_whole(tmp_path: Path) -> None:
    """No sub-files: there is nothing to filter, and the verb must not invent a smaller read."""
    ledger = tmp_path / "tasks" / "TASK-701-inline.md"
    ledger.parent.mkdir(parents=True)
    body = "# TASK-701\n\n## Task\n\nstale cache\n\n## Report\n\n" + RECORD.split("\n", 1)[1]
    ledger.write_text(body, encoding="utf-8")
    result = _cli("read", str(ledger), "phase2")
    assert result.returncode == 0, result.stderr
    # `print` terminates with a newline; the content is otherwise byte-identical, which is the point — an
    # inline ledger has nothing to filter and the verb must not touch it.
    assert result.stdout == body or result.stdout == body + "\n"


def test_an_unreadable_sub_file_is_a_refusal_naming_the_file(tmp_path: Path) -> None:
    """A refusal must not become an empty print — that is the silent skip ST-6 Q4 forbids."""
    ledger = _ledger(tmp_path)
    sub1 = tmp_path / "tasks" / "TASK-700" / "ST-1.md"
    os.chmod(sub1, 0o000)
    try:
        result = _cli("read", str(ledger), "phase2")
    finally:
        os.chmod(sub1, 0o600)
    assert result.returncode == 2
    assert "ST-1.md" in result.stderr
    assert result.stdout == "", "a refusal must not also print a partial read"


def test_an_all_closed_table_is_a_refusal(tmp_path: Path) -> None:
    """A finished task is not an empty one; the verb says so instead of printing nothing."""
    ledger = _ledger(tmp_path, st1="✅ done", st2="✅ done")
    result = _cli("read", str(ledger), "phase2")
    assert result.returncode == 2
    assert "every subtask row" in result.stderr


def test_two_in_work_rows_are_a_refusal(tmp_path: Path) -> None:
    """A pointer that can point twice is not a pointer."""
    ledger = _ledger(tmp_path, st1="🔄 in work", st2="🔄 in work")
    result = _cli("read", str(ledger), "phase2")
    assert result.returncode == 2
    assert "ST-1" in result.stderr and "ST-2" in result.stderr


def test_an_unknown_phase_is_refused_with_the_known_one(tmp_path: Path) -> None:
    """A typo must name the verb's contract, not print a read the caller did not ask for."""
    ledger = _ledger(tmp_path)
    result = _cli("read", str(ledger), "phase9")
    assert result.returncode == 2
    assert "phase2" in result.stderr
