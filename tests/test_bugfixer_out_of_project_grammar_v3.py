"""TASK-120: one grammar for the task file's out-of-project allowlist."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import bugfixer_helpers as jrnl
import pytest

sys.path.insert(0, str(jrnl.SKILL_DIR / "lib"))
from bugfixer import out_of_project as oop  # noqa: E402

PROJECT = Path("/outside-a/project").resolve()
BLOCK = (
    "<!-- out-of-project-writes:begin -->\n"
    "Out-of-project writes: ~/.colima, ~/.gitconfig\n"
    "<!-- out-of-project-writes:end -->\n"
)


def test_constructor_sorts_dedupes_and_keeps_tilde():
    line = oop.constructor(["~/.gitconfig", "~/.colima", "~/.colima"], project=PROJECT)
    assert line == "Out-of-project writes: ~/.colima, ~/.gitconfig"


def test_hash_is_over_the_versioned_canonical_line():
    line = "Out-of-project writes: ~/.colima, ~/.gitconfig"
    expected = hashlib.sha256(
        ("bug-fixer/out-of-project-writes/v1\n" + line + "\n").encode("utf-8")
    ).hexdigest()
    assert oop.hash_line(line) == expected


def test_selector_reads_the_block_and_resolves_tilde(monkeypatch):
    monkeypatch.setenv("HOME", str(Path("/outside-a/home")))
    paths = oop.selector(BLOCK, project=PROJECT)
    assert paths == [
        Path("/outside-a/home/.colima").resolve(),
        Path("/outside-a/home/.gitconfig").resolve(),
    ]
    assert oop.line_of(BLOCK, project=PROJECT) == "Out-of-project writes: ~/.colima, ~/.gitconfig"


@pytest.mark.parametrize(
    "body",
    [
        "out-of-project writes: ~/.colima",  # wrong case
        "Out-of-project writes:~/.colima",  # no separator space
        "Out-of-project writes: ~/.colima,~/.gitconfig",  # wrong delimiter
        "Out-of-project writes: ~/.colima, ",  # trailing space
        " Out-of-project writes: ~/.colima",  # leading space
        "Out-of-project writes: .colima",  # relative
        "Out-of-project writes: ~/.colima, ~/.colima",  # duplicate
        "Out-of-project writes: /etc",  # system tree
        "Out-of-project writes: /outside-a/project",  # the project itself
        "Out-of-project writes: /",  # root
        "Out-of-project writes: ~",  # home root
        "Out-of-project writes: ~/.colima, ~/.gitconfig\r",
    ],
)
def test_selector_fails_closed_on_any_noncanonical_line(body):
    text = "<!-- out-of-project-writes:begin -->\n" + body + "\n<!-- out-of-project-writes:end -->\n"
    with pytest.raises(oop.MalformedAllowlistError):
        oop.selector(text, project=PROJECT)


def test_a_prefix_line_outside_the_block_fails_closed():
    text = "Out-of-project writes: ~/.colima\n" + BLOCK
    with pytest.raises(oop.MalformedAllowlistError, match="outside"):
        oop.selector(text, project=PROJECT)


@pytest.mark.parametrize(
    "text",
    [
        BLOCK + BLOCK,
        "<!-- out-of-project-writes:begin -->\n<!-- out-of-project-writes:end -->\n",
        BLOCK.replace(":end", ":END"),
        "<!-- out-of-project-writes:begin -->\n" + BLOCK,
    ],
)
def test_two_blocks_an_empty_block_or_a_broken_marker_fails_closed(text):
    with pytest.raises(oop.MalformedAllowlistError):
        oop.selector(text, project=PROJECT)


@pytest.mark.parametrize(
    "raw", ["~/.a,b", "~/a b", "~/a\nb", "", "/", "~", "relative/x"]
)
def test_constructor_refuses_a_path_the_grammar_cannot_hash(raw):
    with pytest.raises(oop.MalformedAllowlistError):
        oop.constructor([raw], project=PROJECT)


def test_replace_block_updates_only_the_block():
    text = "## Task\nfix\n\n" + BLOCK + "\n## Report\nx\n"
    updated = oop.replace_block(text, "Out-of-project writes: ~/.ssh-example")
    assert "~/.ssh-example" in updated
    assert "## Report\nx" in updated
    assert "~/.colima" not in updated
    assert oop.replace_block(text, None) == "## Task\nfix\n\n\n## Report\nx\n"
