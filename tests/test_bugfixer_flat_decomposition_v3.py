"""TASK-095 ST-7: flat subtask wording and generated layout."""

# ruff: noqa: I001

from __future__ import annotations

import re
import sys

import bugfixer_helpers as helpers
sys.path.insert(0, str(helpers.SKILL_DIR / "lib"))
from bugfixer import mirror  # noqa: E402


def test_skill_and_readme_define_sibling_rows_and_files() -> None:
    """The operator documents must describe flat decomposition consistently."""
    for path in (helpers.SKILL_DIR / "SKILL.md", helpers.SKILL_DIR / "README.md"):
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert re.search(r"flat.{0,80}(?:sibling|never nested)", text, re.IGNORECASE)
        assert "sibling row" in text
        assert "sibling file" in text
        assert "(for ST-<k>)" in text
        assert "ST-<k>/ST-<m>.md" in text
        assert re.search(r"(?:not read|invalid|unreadable)", text, re.IGNORECASE)


def test_flat_decomposition_example_uses_a_parent_table_row() -> None:
    """The example uses a parent-table row and never a nested path."""
    text = (helpers.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "| ST-7 |" in text
    assert "(for ST-3)" in text
    assert "ST-<k>/ST-<m>.md" in text
    assert "not read" in text


def test_mirror_layout_has_no_nested_subtask_directory(tmp_path) -> None:
    """Generated subtask files remain siblings beside main.md."""
    user = tmp_path / "TASK-095-fixture.md"
    user.write_text(
        "STATUS: RUNNING\n\n"
        "## Task\n\nflat fixture\n\n"
        "## Subtasks\n\n"
        "| # | Subtask | File | Status |\n"
        "|---|---|---|---|\n"
        "| ST-3 | parent work | [`ST-3.md`](ST-3.md) | ⬜ open |\n"
        "| ST-7 | clarify layout (for ST-3) | [`ST-7.md`](ST-7.md) | ⬜ open |\n",
        encoding="utf-8",
    )
    result = mirror.build_mirror(user, project=tmp_path)

    assert all(path.parent == result.main.parent for path in result.subtasks)
    assert not list(result.main.parent.glob("ST-*/"))
