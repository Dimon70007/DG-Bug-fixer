"""An instrument that reads nothing refuses instead of reporting a confident zero (TASK-086 ST-26).

Measured 2026-11-29: `probes/st3_skill_reread.py` globbed `agent-transcripts/*.jsonl`, found **0**
files — every transcript is one directory down, `<uuid>/<uuid>.jsonl` — and printed a complete report
anyway: `sessions: 0`, `entries: 0`, `volume: 0 tokens`. The shape of that output is identical to a real
result, and the conclusion it invites ("the instruction is never re-read") is the opposite of the truth:
**133** sessions exist and the corrected probe counts **170** entries of this skill's text in them.

Three properties are pinned here, each of which was wrong before:

* an empty corpus raises :class:`bugfixer.measurement.Unmeasurable` naming the pattern it tried,
  rather than returning a list to be counted;
* the tool-call bound the control relies on is read from the record shape the transcripts use —
  `{"message": {"content": [{"type": "tool_use"}]}}` — so the control can actually fail. It used to
  return `0` for every session, making the control compare `N > 0`;
* the entry counter matches only **this** plugin's `SKILL.md`. Matching the file name alone counted
  **469** entries where **165** were this skill's, because the machine carries several other skills.

The empty-corpus case is exercised on a temporary directory, not on the real transcript tree: a test
whose verdict depends on how many sessions this machine happens to have is not a test of the rule.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import bugfixer_helpers as helpers
import pytest

PROBE = helpers.SKILL_DIR / "probes" / "st3_skill_reread.py"


def _probe():
    """The probe module, imported by path: it is a script, not an installed package.

    Returns:
        The imported module.

    Raises:
        AssertionError: When the probe is missing — absence would make every check vacuous.
    """
    assert PROBE.is_file(), f"the probe is missing: {PROBE}"
    if str(helpers.SKILL_DIR / "lib") not in sys.path:
        sys.path.insert(0, str(helpers.SKILL_DIR / "lib"))
    spec = importlib.util.spec_from_file_location("st3_skill_reread_under_test", PROBE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_an_empty_transcript_directory_refuses_instead_of_counting_zero(tmp_path: Path) -> None:
    """The defect itself: `0` sessions was printed as a result, not reported as no input."""
    module = _probe()
    empty = tmp_path / "agent-transcripts"
    empty.mkdir()

    with pytest.raises(module.measurement.Unmeasurable) as excinfo:
        module.sessions_under(empty)

    message = str(excinfo.value)
    assert "*/*.jsonl" in message, "the refusal does not name the pattern it tried"
    assert str(empty) in message, "the refusal does not name the directory it read"


def test_the_correct_level_is_read_and_a_wrong_one_is_not(tmp_path: Path) -> None:
    """One directory down is where transcripts live; the top level holds none.

    Both halves are on one stand, because the point is that the two levels differ — a test that only
    finds the nested file would pass against a glob that searched both, which is a different rule.
    """
    module = _probe()
    root = tmp_path / "agent-transcripts"
    (root / "session-1").mkdir(parents=True)
    (root / "session-1" / "session-1.jsonl").write_text("{}\n", encoding="utf-8")

    found = module.sessions_under(root)
    assert [path.name for path in found] == ["session-1.jsonl"]
    assert list(root.glob("*.jsonl")) == [], (
        "the stand must not also present the file at the top level, or the test proves nothing "
        "about which level the probe reads"
    )


def test_the_tool_call_bound_is_read_from_the_transcript_shape(tmp_path: Path) -> None:
    """The control compares entries against tool calls; it read `0` for every session before.

    Measured on the real tree: the content-block shape yields **35 904** tool calls across 133
    sessions, which is the bound the control needs. The record-key shape returned nothing.
    """
    module = _probe()
    transcript = tmp_path / "one.jsonl"
    records = [
        {
            "role": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "reading"},
                    {"type": "tool_use", "name": "Read", "input": {"path": "/x/SKILL.md"}},
                    {"type": "tool_use", "name": "Grep", "input": {"pattern": "x"}},
                ]
            },
        },
        {"role": "user", "message": {"content": [{"type": "text", "text": "ok"}]}},
    ]
    transcript.write_text("\n".join(json.dumps(record) for record in records), encoding="utf-8")

    parsed = module._records(transcript)
    assert module._tool_calls(parsed) == 2, "tool calls are content blocks, not record keys"


def test_the_entry_counter_ignores_other_plugins_skills(tmp_path: Path) -> None:
    """Only this plugin's `SKILL.md` is this skill's text.

    Measured: `469` name-only matches against `165` that belong to this plugin. A counter that reports
    the larger number answers a question nobody asked — it says how often *any* instruction was read.
    """
    module = _probe()
    mark = module.SKILL_MARK
    own = f"/…/skills/{mark}/SKILL.md"
    foreign = "/Users/x/.cursor/plugins/cache/cursor-public/superpowers/SKILL.md"
    assert mark not in foreign, (
        "the stand's own skill name appears in the foreign path, so this test cannot tell them apart"
    )
    text = json.dumps(
        {
            "role": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Read", "input": {"path": own}},
                    {"type": "tool_use", "name": "Read", "input": {"path": foreign}},
                ]
            },
        }
    )

    assert module._skill_entries([], text) == 1, (
        "another plugin's SKILL.md was counted as this skill's text"
    )
    assert mark == "bug-fixer", (
        "the skill id must come from its own frontmatter, not the directory it happens to sit in — "
        "in a stand that directory is called `plugin`"
    )
