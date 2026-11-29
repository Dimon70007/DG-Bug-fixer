"""The skill says why a hypothesis exists, and how to ask the operator (TASK-086 ST-28).

Two gaps, both measured before the text was written:

* the iron rule said *"production code may be edited only as a probe of a named hypothesis"* — a
  constraint on the act, with nothing about what the act is **for**. The word "location" appeared
  nowhere. The cost, on a real run: a hypothesis was confirmed, the run reached `DONE`, and no sentence
  named the place in the code where the cause lived — every guard satisfied, because no guard asks where.
* step 0.3 said *"clarify the task: 3–7 questions"* and listed seven **topics**. Nothing said how to
  present a question. Measured the same day: a choice was put between two options with no statement of
  what either implied, and the operator had to reconstruct the trade-off before he could answer.

The operator's two rulings of 2026-11-29 are what these tests hold:

* the purpose is **prose, not a field with a guard** — a `Location` requirement the gate checks would
  only prove the field is non-empty, and a field that can be filled with a lie is worse than a sentence
  asking for the truth;
* the question shape **is** pinned by a test on the skill text, the way the phase-exit guards are.

The guards are per-section, not whole-file: a sentence anywhere in a 1 400-line document proves nothing
about the section an agent reads when it writes a hypothesis or asks a question.
"""

from __future__ import annotations

import re

from test_bugfixer_skill import _skill_text


def _hypothesis_section() -> str:
    """The part of `SKILL.md` that introduces the hypothesis format.

    Returns:
        The section text, from its heading to the next level-2 heading.
    """
    text = _skill_text()
    start = text.index("## Hypothesis format")
    return text[start : text.index("\n## ", start + 3)]


def _phase_zero() -> str:
    """The part of `SKILL.md` that holds step 0.3.

    Returns:
        The section text, from `## Phase 0` to the next level-2 heading.
    """
    text = _skill_text()
    start = text.index("## Phase 0")
    return text[start : text.index("\n## ", start + 3)]


def test_the_skill_says_what_a_hypothesis_is_for() -> None:
    """The purpose, stated where the format is introduced — localise the defect, fix its cause."""
    section = _hypothesis_section()
    lowered = section.lower()
    assert "where the error is born" in lowered, (
        "the hypothesis section does not say the work is to find where the error is born"
    )
    assert "file, function and line range" in lowered or "file, function, line range" in lowered, (
        "the section does not say what a location looks like, so 'localise it' stays a slogan"
    )
    assert "measured on a real run" in lowered or "a run reached `done`" in lowered, (
        "the section states the rule without the observation that produced it"
    )


def test_the_skill_says_the_location_belongs_in_mechanism() -> None:
    """Prose, not a field: `Mechanism` carries the place, and the skill says so where it lists fields.

    The operator's ruling (2026-11-29): a `Location` field checked by the gate would only prove the field
    is non-empty. The requirement therefore lives in the field the format already has, and the template
    line has to show it — a field described as "how the cause produces the symptom" gives no slot for a
    place, which is exactly the gap this closes.
    """
    section = _hypothesis_section()
    mechanism_line = next(
        (line for line in section.splitlines() if line.startswith("| Mechanism |")),
        "",
    )
    assert mechanism_line, "the field table has no Mechanism row"
    assert re.search(r"where the cause lives", mechanism_line, re.IGNORECASE), (
        "the Mechanism row still describes only the mechanism, not where it lives: "
        f"{mechanism_line!r}"
    )


def test_the_skill_states_the_three_parts_of_a_question() -> None:
    """Problem in full, every option with pros and cons, and a path for "none of these"."""
    section = _phase_zero()
    lowered = section.lower()
    assert "how to ask" in lowered, "step 0.3 has no guidance on *how* to present a question"
    assert "in full" in lowered and "measured" in lowered, (
        "the first required part — the problem stated in full, with what was measured — is missing"
    )
    assert "pros and cons" in lowered, (
        "questions must carry the pros and cons of every option, not just the options"
    )
    assert "none of them fits" in lowered or "none of these" in lowered, (
        "there is no stated path for the operator to answer 'neither', so he has to invent a third option"
    )


def test_the_topic_table_survives_as_examples() -> None:
    """The shape is added beside the topics, not instead of them.

    DoD-2 is explicit: the topic table stays as examples of **what** to ask. A rewrite that replaced the
    topics with a format lecture would lose the seven subjects that were measured to matter.
    """
    section = _phase_zero()
    for topic in ("What exactly is wrong", "How to verify", "Already tried?"):
        assert topic in section, f"the topic table lost {topic!r}"
    assert "how to ask" in section.lower(), (
        "the question shape is not beside the topics, so a reader gets one or the other"
    )
