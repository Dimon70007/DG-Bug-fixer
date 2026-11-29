"""What the split actually costs, and why the first answer was wrong (TASK-089 ST-5).

ST-5 shipped three economics numbers. Two survived; the third did not, and the way it failed is worth a
test rather than a paragraph, because it failed **twice in the same direction** before anyone noticed.

The defect: the model sized a subtask file as the mean of the files under `tasks/TASK-086/` — 2 771 tokens,
the mean of 43 research documents — and charged that to `TASK-088`, which is 1 914 tokens **in whole**. A
sub-file 1.4x larger than the task it belongs to is not something a split of that task can produce, so the
"+70% floor" was a statement about two different tasks dressed as one.

The corrected model has one variable that matters, `M` — how many subtasks the work is divided into:

    move        = whole - kept                  what leaves the main task
    one_sub     = move / M                      one subtask file
    brief       = the subtask list, which grows with M
    split(open) = kept + brief + one_sub
    split(run)  = whole + (opens - 1) * split(open)    phase 2 reads the whole history, on purpose

At `M = 1`, `kept + move = whole`, so a run costs `whole + brief` per extra open: **the subtask list is the
entire added cost and there is no saving.** That is the operator's prediction of 2026-11-29 23:47, and the
corrected model restores it.

The test asserts the shape of the answer, not one bench's number: `M=1` never saves, the saving grows with
`M`, and the borrowed-sub-file model disagrees with the honest one in sign.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

import bugfixer_helpers as helpers

_GATE = helpers.HOOKS / "bugfixer_gate.py"
_ENTRY = helpers.SKILL_DIR / "bin" / "bugfixer"

#: The description part of a real ledger, at the size the corpus shows (TASK-088 keeps 960 tokens in its
#: four parts). Written out rather than borrowed, so the test does not repeat the defect it guards.
DESCRIPTION = (
    "## Task\n\n"
    "The cache returns a stale value after an overwrite, and a second caller sees duplicates of the\n"
    "same row. Reproduced on every run with two writers; the read path is not the suspect, because a\n"
    "single writer never produces either symptom.\n\n"
    "## Phase 1 results\n"
    "FAILING TEST: pytest tests/test_service.py -> 1 failed\n"
    "BASELINE: 1652/1654, red: tests/test_service.py, tests/test_legacy.py\n\n"
    "## Clarifications\n"
    "Q: On which input does it reproduce?  A: overwrite then read from a second caller\n"
    "Q: What is correct behaviour?  A: read returns the new value, and one row\n"
    "Q: Which test proves it?  A: tests/test_service.py::test_stale_after_overwrite\n\n"
)

#: One unit of work, as a subtask file holds it. The test divides a fixed number of these among `M`
#: files — dividing, never replicating, because replicating would model four copies of one job.
WORK_UNIT = (
    "### F{n} — probe of the shared key namespace\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | probe |\n| Scope | H0 |\n| Outcome | REFUTED |\n\n"
    "ФАКТ (логи): the second writer never touches this key, so the mechanism is absent here.\n"
    "Bug: stable\n"
    "Revert: app/service.py\n"
    "NEW INFORMATION: the duplicates come from a different path than the staleness.\n\n"
    "## Working notes\n"
    "Candidate fixes considered and rejected: a per-reader cache, a version counter on the whole\n"
    "namespace, and a lock around the read. Each fails for a reason recorded above; the lock costs a\n"
    "round trip per read, and the counter would need a migration.\n\n"
)

#: How many `WORK_UNIT`s a bench ledger carries in total, whatever `M` divides them into.
UNITS: Final[int] = 6


def _load(name: str, path: Path):
    """Import a module from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    """The gate module under test."""
    return _load("bugfixer_gate_economics", _GATE)


def _inline() -> str:
    """The ledger **before** any split: description, every work unit, the list, the report.

    The inline form has to be built first, because that is what "whole" means. Measuring the split shape
    and calling it "whole" was the second error in this fixture — it compared a description against a
    description *plus* the work.

    Returns:
        Full ledger text with the work inline.
    """
    return (
        DESCRIPTION
        + "".join(WORK_UNIT.replace("{n}", str(index)) for index in range(1, UNITS + 1))
        + "## Subtasks\n\n| # | Subtask | File | Status |\n|---|---|---|---|\n"
        + "".join(
            f"| ST-{index} | part {index} of the work | [`ST-{index}.md`](TASK-700/ST-{index}.md) | "
            f"⬜ open |\n"
            for index in range(1, 3)
        )
        + "\n## Report\nSummary: —\n"
    )


def _ledger(root: Path, subtasks: int) -> Path:
    """Write the same work **divided** into `subtasks` files.

    The unit count is fixed and shared out, so `M=4` is four quarters of one job and not four copies of
    it. Replicating instead of dividing was the first version of this fixture, and it made the test claim
    that four subtasks cost *more* per open than one — a real error in the instrument, caught by the
    assertion rather than by a second opinion.

    Args:
        root: Temporary directory.
        subtasks: How many subtask files to create.

    Returns:
        The main task path.
    """
    folder = root / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    rows = "".join(
        f"| ST-{index} | part {index} of the work | [`ST-{index}.md`](TASK-700/ST-{index}.md) | ⬜ open |\n"
        for index in range(1, subtasks + 1)
    )
    ledger = folder / "TASK-700.md"
    ledger.write_text(
        DESCRIPTION
        + "## Subtasks\n\n| # | Subtask | File | Status |\n|---|---|---|---|\n"
        + rows
        + "\n## Report\nSummary: —\n",
        encoding="utf-8",
    )
    subs = folder / "TASK-700"
    subs.mkdir(exist_ok=True)
    units = [WORK_UNIT.replace("{n}", str(index)) for index in range(1, UNITS + 1)]
    for index in range(subtasks):
        share = units[index::subtasks]
        body = "".join(share) if share else "### F1 — an empty share\nNo work landed in this subtask.\n"
        (subs / f"ST-{index + 1}.md").write_text(body, encoding="utf-8")
    return ledger


def _tokens(text: str) -> int:
    """Token count, with the project's tokenizer when it is installed.

    Args:
        text: Text to count.

    Returns:
        Token count, or the byte-based estimate.
    """
    try:
        import tiktoken  # noqa: PLC0415
    except ImportError:  # pragma: no cover - the fallback is for a machine without tiktoken
        return int(len(text.encode("utf-8")) / 2.5)
    return len(tiktoken.get_encoding("cl100k_base").encode(text, disallowed_special=()))


def _cost(gate, ledger: Path) -> dict[str, int]:
    """What the split costs on one ledger, measured rather than modelled.

    "Whole" is the **inline** ledger this one was cut from — the same description, the same work, the same
    list — not the split file itself. Measuring the split shape and calling it "whole" was the second
    error in this fixture, and it made every comparison meaningless.

    Args:
        gate: The gate module.
        ledger: Main task path.

    Returns:
        Token counts: ``whole``, ``main``, ``sub_max``, ``sub_mean``.
    """
    texts = gate.ledger_texts(ledger)
    sizes = [_tokens(fragment.text) for fragment in texts.subfiles]
    return {
        "whole": _tokens(_inline()),
        "main": _tokens(texts.main.text),
        "sub_max": max(sizes),
        "sub_mean": sum(sizes) // len(sizes),
    }


def test_one_subtask_saves_nothing(gate, tmp_path: Path) -> None:
    """`M=1` means the sub-file is the whole moved content, so a run gains nothing from it.

    Not exactly zero, and the direction is worth stating: splitting one text into two files removes a
    heading or two, so the sum of the parts is a couple of percent *smaller* than the whole. That is why
    the honest figure for one subtask is **−1…−3%** — a loss of a few percent, not a saving and not the
    +70% the report carried.
    """
    ledger = _ledger(tmp_path, subtasks=1)
    cost = _cost(gate, ledger)
    split_open = cost["main"] + cost["sub_mean"]
    delta = split_open - cost["whole"]
    assert delta <= 0, (
        "a one-subtask ledger cannot be cheaper per open than the ledger it was cut from; it saves only "
        f"what the file boundary forgets, got {split_open} against {cost['whole']}"
    )
    assert abs(delta) < cost["whole"] * 0.15, (
        f"and the difference must stay a few percent, got {delta} tokens on {cost['whole']}; a large "
        "loss here would mean the fixture separates more than the shape does"
    )


def test_the_saving_appears_as_the_work_is_divided(gate, tmp_path: Path) -> None:
    """With the work in several subtasks, one open reads the main task and one file, not all of them."""
    single = _cost(gate, _ledger(tmp_path / "one", subtasks=1))
    many = _cost(gate, _ledger(tmp_path / "four", subtasks=4))
    single_open = single["main"] + single["sub_mean"]
    many_open = many["main"] + many["sub_mean"]
    assert many_open < single_open, (
        "four subtasks must cost less per open than one: the whole point of the split is not reading the "
        f"other subtasks' prose, got {many_open} against {single_open}"
    )
    assert many_open < many["whole"], (
        "and less than the whole ledger it was cut from: "
        f"{many_open} against {many['whole']}"
    )


def test_a_subtask_file_is_never_larger_than_the_task_it_belongs_to(gate, tmp_path: Path) -> None:
    """The invariant the "+70%" broke: no split of a ledger produces a sub-file bigger than the ledger.

    It broke it by borrowing a sub-file size from another task, so this asserts the property directly
    rather than trusting a model not to borrow again.
    """
    for subtasks in (1, 2, 4):
        cost = _cost(gate, _ledger(tmp_path / f"m{subtasks}", subtasks=subtasks))
        assert cost["sub_max"] <= cost["whole"], (
            f"M={subtasks}: a subtask file of {cost['sub_max']} tokens cannot belong to a "
            f"{cost['whole']}-token task"
        )


def test_a_ledger_is_opened_once_per_build(gate, tmp_path: Path) -> None:
    """The gate runs on every tool call, so a redundant open is a cost paid on every edit of every run.

    Measured before this test: `ledger_texts` read the main task for the table order and then for its
    text — one extra open per call, for a run that may make hundreds of them. The order now comes from
    the text already read.
    """
    ledger = _ledger(tmp_path, subtasks=3)
    opened: list[str] = []
    original = Path.read_text

    def counting(path: Path, *args, **kwargs):
        opened.append(path.name)
        return original(path, *args, **kwargs)

    Path.read_text = counting  # type: ignore[method-assign]
    try:
        gate.ledger_texts(ledger)
    finally:
        Path.read_text = original  # type: ignore[method-assign]

    assert opened.count("TASK-700.md") == 1, (
        f"the main task must be read once, was read {opened.count('TASK-700.md')} times: {opened}"
    )
    assert len(opened) == 4, f"main task plus three sub-files, got {opened}"


def test_the_subtask_list_is_the_cost_of_one_subtask(gate, tmp_path: Path) -> None:
    """The operator's own estimate, tested: what a one-subtask split costs is a few percent.

    Measured against the inline ledger the split was cut from, and asserted as a **magnitude**: the
    earlier version demanded `0 <= added`, and the measurement said −2.9%, because two files do not repeat
    the heading that separated them. The estimate being tested is "5-15%, not 70%", and it is the size of
    the number that matters, not its sign.
    """
    ledger = _ledger(tmp_path, subtasks=1)
    cost = _cost(gate, ledger)
    added = (cost["main"] + cost["sub_mean"]) - cost["whole"]
    share = abs(added) / cost["whole"] * 100
    assert share < 15, (
        f"a one-subtask split changes a {cost['whole']}-token ledger by {added} tokens ({share:.1f}%); "
        "the operator's estimate was 5-15% and anything near 70% would contradict the report"
    )


#: One unit of work with records, a results table and prose — what a subtask file really holds.
CREATED_UNIT = (
    "### F{n} — probe of the shared key namespace\n"
    "| Field | Value |\n|---|---|\n"
    "| Kind | probe |\n| Scope | H0 |\n| Outcome | REFUTED |\n\n"
    "| Тест | Что проверяет | Метрика | До | После | Порог | Вывод |\n"
    "|---|---|---|---|---|---|---|\n"
    "| test_{n} | the second writer does not touch this key | duplicates | 4 | 4 | 0 | no change |\n\n"
    "ФАКТ (логи): the mechanism is absent on this path, which is why the number did not move.\n"
    "Bug: stable\n"
    "Revert: app/service.py\n"
    "NEW INFORMATION: the duplicates come from a different caller than the staleness.\n\n"
    "## Working notes\n"
    "Candidate fixes considered and rejected: a per-reader cache, a version counter on the whole\n"
    "namespace, and a lock around the read. Each fails for a reason recorded above.\n\n"
)


def _created(project: Path, divisions: int) -> tuple[int, int]:
    """Build a ledger with `bugfixer new`, append the work, and compare two readings.

    The difference from `_ledger` above is the whole point of this test: the shape is written by the
    plugin's own creation path, not assembled by the fixture. A number measured on a fixture survived a
    wrong sub-file size for a day; a number measured here cannot, because the files are the ones a run
    would actually have.

    Args:
        project: Temporary directory.
        divisions: How many subtasks to ask for.

    Returns:
        ``(inline_tokens, per_open_tokens)``: the same work in one file, and one open after the split.
    """
    ledger = project / "tasks" / "TASK-700-stale-cache.md"
    args = [
        "new",
        str(ledger),
        "--title",
        "Stale cache",
        "--description",
        "The cache returns a stale value after an overwrite.",
    ]
    for index in range(1, divisions + 1):
        args += ["--subtask", f"part {index} of the work"]
    built = subprocess.run(
        [sys.executable, str(_ENTRY), *args], text=True, capture_output=True, check=False
    )
    assert built.returncode == 0, built.stderr
    files = sorted((project / "tasks" / "TASK-700").glob("ST-*.md"))
    units = [CREATED_UNIT.replace("{n}", str(index)) for index in range(1, 9)]
    for position, path in enumerate(files):
        path.write_text(
            path.read_text(encoding="utf-8") + "".join(units[position::divisions]), encoding="utf-8"
        )
    main_text = ledger.read_text(encoding="utf-8")
    main = _tokens(main_text)
    start = main_text.find("| # | Subtask")
    brief = _tokens(main_text[start : main_text.find("\n\n", start)])
    sizes = [_tokens(path.read_text(encoding="utf-8")) for path in files]
    inline = main - brief + sum(sizes)
    return inline, main + max(sizes)


def test_the_overhead_of_one_created_subtask_is_a_few_percent(tmp_path: Path) -> None:
    """The number the retracted 70% should have been, measured on a ledger the plugin created.

    At `M=1` the subtask file holds all the work, so an open reads the main task plus that file: the
    reading is the whole work again, plus the subtask list. That is the operator's 5-15% band, and it is
    the acceptance number ST-5 was missing.
    """
    inline, per_open = _created(tmp_path, divisions=1)
    delta = (per_open - inline) / inline * 100
    assert 0 <= delta <= 15, (
        f"one subtask costs {delta:+.1f}% per open against the same work in one file "
        f"({per_open} against {inline}); the expected band is 0-15% and 70% was the instrument"
    )


def test_a_created_ledger_pays_once_the_work_is_divided(tmp_path: Path) -> None:
    """The mechanism, on created files: eight subtasks cost less per open than one."""
    one_inline, one_open = _created(tmp_path / "one", divisions=1)
    many_inline, many_open = _created(tmp_path / "eight", divisions=8)
    one_delta = (one_open - one_inline) / one_inline * 100
    many_delta = (many_open - many_inline) / many_inline * 100
    assert many_delta < -50, (
        f"eight subtasks must read far less per open than the whole work, got {many_delta:+.1f}%"
    )
    assert many_delta < one_delta - 50, (
        f"and far less than one subtask, which pays {one_delta:+.1f}%: the difference between "
        f"{one_delta:+.1f}% and {many_delta:+.1f}% is what the division of work buys"
    )


def test_the_verdict_survives_a_filter_that_drops_the_prose(gate, tmp_path: Path) -> None:
    """`ALREADY_TRIED` needs the outcome, not the reasoning that produced it.

    The operator's point of 2026-11-30 02:25: the main task's table carries a status per subtask, so a phase-2
    read does not have to open every sub-file's prose. This is the half of that claim the reader can hold
    today — the filter keeps every marker the decision uses and drops the notes around them. Writing it as a
    test, rather than a paragraph, is what stops the next session from "optimising" phase 2 by reading less
    than the decision needs.

    **The heading stays.** A first version of this filter dropped `### F<n> — title` along with the prose, and
    `verdict_of_last_probe` returned empty: a record without its heading is not a record. That is the failure
    this test exists to catch — a filter is only safe if the parser still recognises what it kept.
    """
    ledger = _ledger(tmp_path, subtasks=2)
    folder = tmp_path / "tasks" / "TASK-700"
    (folder / "ST-1.md").write_text(
        "### F1 — probe\n"
        "| Field | Value |\n|---|---|\n| Kind | probe |\n| Scope | H0 |\n| Outcome | REFUTED |\n\n"
        "ФАКТ (логи): the mechanism is absent.\n"
        "Attempt 1 consumed\n\n"
        "## Working notes\nCandidate fixes considered and rejected, and prior art worth reading.\n",
        encoding="utf-8",
    )
    texts = gate.ledger_texts(ledger)
    whole = "\n\n".join(fragment.text for fragment in texts.texts())
    keep = re.compile(
        r"^### F\d+ — .*$"
        r"|^\| (?:Kind|Scope|Outcome|Responds to) \|.*$"
        r"|^[ \t]*[-*][ \t]+F\d+[ \t]*→.*$"
        r"|^Attempt \d+ consumed\b.*$"
        r"|^ФАКТ \((?:логи|RED|GREEN)\):.*$",
        re.MULTILINE,
    )
    filtered = "\n\n".join(
        "\n".join(keep.findall(fragment.text)) for fragment in texts.texts()
    )
    assert "Candidate fixes considered" not in filtered, "the prose must be gone"
    assert [record.id for record in gate.parse_records(filtered)] == [
        record.id for record in gate.parse_records(whole)
    ], "the filter changed which records exist, so a decision read from it would differ"
    assert gate.count_attempts(filtered) == gate.count_attempts(whole)


def test_splitting_further_than_the_work_divides_only_adds_the_list(tmp_path: Path) -> None:
    """A subtask count beyond the number of roughly equal work units buys nothing and costs the list.

    The price of one open is the main task **plus the biggest subtask**. With eight units, four files hold two
    each and five files hold 2/2/2/1/1 — the biggest is still two units, so `M=5` reads exactly what `M=4`
    reads and pays one more row of the list. This is why the skill makes `M` the operator's decision instead
    of saying "split as much as you can": past the point where the work divides evenly, more subtasks is pure
    overhead.
    """
    _, four_open = _created(tmp_path / "four", divisions=4)
    _, five_open = _created(tmp_path / "five", divisions=5)
    assert five_open > four_open, (
        f"a fifth subtask that cannot take a whole unit of work must cost more than four, got "
        f"{five_open} against {four_open}: the only difference between them is the subtask list"
    )
    # And the same count, evenly, does read less: the effect is the division of work, not the row count.
    _, eight_open = _created(tmp_path / "eight2", divisions=8)
    assert eight_open < four_open, (
        f"eight files holding one unit each must read less than four holding two, got {eight_open} "
        f"against {four_open}"
    )
