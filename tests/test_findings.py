"""Line numbers from Ruff, basedpyright, pylint and ast meet the source's text on the same line."""

from __future__ import annotations

import pytest
from _findings import located
from slopcheck.shared import comments_by_line

# Characters str.splitlines breaks at, but Python and the tools don't count as new lines.
NOT_LINE_BREAKS = ["\f", "\v", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("character", NOT_LINE_BREAKS)
def test_a_character_python_doesnt_break_at_keeps_the_line_text(character: str) -> None:
    source = f's = "a{character}b"\nimport os\n'

    assert located(source, 2) == ("<module>", "import os")


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_every_line_ending_python_counts_starts_a_new_line(newline: str) -> None:
    source = f"s = 1{newline}import os{newline}"

    assert located(source, 2) == ("<module>", "import os")


def test_comments_in_code_that_doesnt_tokenize_keep_their_lines() -> None:
    assert comments_by_line("x = (\u2028\n# noqa\n") == {2: "# noqa"}
