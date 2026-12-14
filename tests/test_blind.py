"""blind.py's suppression stripping: only plainpy asks for reasoned suppressions, so blinded copies drop them."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest
from blind import SUPPRESSION, strip_suppressions
from hypothesis import assume, given, settings
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parent.parent
SOURCES = [*REPO.glob("scripts/**/*.py"), *REPO.glob("evals/*.py"), *REPO.glob("evals/review/*.py")]
# This repo's own code, never the downloaded problems.
CORPUS = [path.read_text(encoding="utf-8") for path in sorted(SOURCES)]
MARKERS = [
    "# noqa",
    "# noqa: E501",
    "# NOQA:E501,F401",
    "# type: ignore",
    "# type: ignore[attr-defined]",
    "# pyright: ignore[reportAttributeAccessIssue]",
    "# pragma: no cover",
    "# pylint: disable=too-many-arguments",
    "# slopcheck: allow SLP001 because plugins subclass it",
]
# Any text but the two characters that end a comment, so form feeds and U+2028 come up too.
PROSE = st.text(st.characters(codec="utf-8", exclude_characters="\r\n"), max_size=15)
COMMENTS = st.one_of(
    st.sampled_from(MARKERS),
    st.builds(lambda prose, marker: f"# {prose}  {marker}", PROSE, st.sampled_from(MARKERS)),
    st.builds(lambda prose: f"# {prose}", PROSE),
)
# Statements that are easy to get wrong when cutting comments, and that this repo's own code rarely or never has.
TRICKY = st.one_of(
    st.builds(
        lambda prefix, quote, marker: f"s = {prefix}{quote}{marker}{quote}\n",
        st.sampled_from(["", "r", "b", "rb", "f", "rf"]),
        st.sampled_from(['"', "'", '"""', "'''"]),
        st.sampled_from(MARKERS),
    ),
    st.sampled_from(
        [
            "s = f\"{'# noqa'}\"\n",  # quotes nested in an f-string
            's = f"{"# noqa"}"\n',  # the same quotes nested, from Python 3.12
            'q = """\n# noqa\n"""\n',
            "x = 1 + \\\n    2\n",  # a backslash continuation
            "x = [\n    1,\n    2,\n]\n",
            "match x:\n    case 1:\n        pass\n    case _:\n        pass\n",
        ]
    ),
)
INDENT = re.compile(r"^(?:    )+", re.MULTILINE)
PROPERTIES = settings(deadline=None)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x = 1  # noqa: E501\n", "x = 1\n"),
        ("x = 1  # NOQA\n", "x = 1\n"),
        ("class A:  # slopcheck: allow SLP001 because plugins subclass it\n    pass\n", "class A:\n    pass\n"),
        ("x = 1  # long URL  # noqa: E501\n", "x = 1 # long URL\n"),  # the reason stays; ruff format respaces it
        ("    # type: ignore[attr-defined]\n", "\n"),  # a comment alone on its line leaves the line blank
        ('q = """\nselect 1\n"""  # noqa: E501\n', 'q = """\nselect 1\n"""\n'),
        ("x = 1  # noqa", "x = 1\n"),  # no newline at the end of the file
        ('msg = f"see # noqa {x}"  # noqa: E501\n', 'msg = f"see # noqa {x}"\n'),
        ("x = 1  # noqa\ry = 2\r", "x = 1\ny = 2\r"),  # a lone \r ends a line of Python too
    ],
)
def test_suppressions_are_cut(source: str, expected: str) -> None:
    assert strip_suppressions(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        's = "x  # noqa"\n',
        'def f():\n    """Use # noqa sparingly."""\n',
        "x = 1  # we avoid noqa here\n",
    ],
)
def test_text_that_only_looks_like_a_suppression_stays(source: str) -> None:
    assert strip_suppressions(source) == source


def test_line_breaks_python_ignores_dont_shift_the_cut() -> None:
    """str.splitlines also breaks at form feeds and U+2028, which tokenize doesn't count as new lines."""
    source = 'x = "a\u2028bcdefghijk"\ny = 2  # noqa: E501\n'
    assert strip_suppressions(source) == 'x = "a\u2028bcdefghijk"\ny = 2\n'


@st.composite
def with_comments(draw: st.DrawFn) -> str:
    """One of this repo's files, or none, then a few tricky statements, with comments, suppressions among them,
    put at the end of some lines. Some land inside strings, where they are only text and must stay.

    The layout varies too: tabs for indentation, and CRLF or lone CR line endings, which this repo never uses."""
    base = draw(st.one_of(st.just(""), st.sampled_from(CORPUS)))
    tricky = draw(st.lists(TRICKY, min_size=1, max_size=4))
    lines = (base + "".join(tricky)).splitlines(keepends=True)
    for _ in range(draw(st.integers(1, 6))):
        row = draw(st.integers(0, len(lines) - 1))
        lines[row] = lines[row].rstrip("\n") + "  " + draw(COMMENTS) + "\n"

    source = "".join(lines)
    if draw(st.booleans()):
        source = INDENT.sub(lambda indent: indent[0].replace("    ", "\t"), source)

    source = source.replace("\n", draw(st.sampled_from(["\n", "\r\n", "\r"])))

    try:
        ast.parse(source)
    except SyntaxError:
        assume(False)

    return source


def tokens(source: str) -> list[tokenize.TokenInfo]:
    return list(tokenize.generate_tokens(io.StringIO(source, newline="").readline))  # as Python splits lines


def code_tokens(source: str) -> list[str]:
    skipped = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE}
    return [token.string for token in tokens(source) if token.type not in skipped]


@PROPERTIES
@given(with_comments())
def test_stripping_changes_no_code(source: str) -> None:
    stripped = strip_suppressions(source)

    assert ast.dump(ast.parse(stripped)) == ast.dump(ast.parse(source))
    assert code_tokens(stripped) == code_tokens(source)


@PROPERTIES
@given(with_comments())
def test_no_suppression_is_left(source: str) -> None:
    comments = [token.string for token in tokens(strip_suppressions(source)) if token.type == tokenize.COMMENT]

    assert [comment for comment in comments if SUPPRESSION.search(comment)] == []


@PROPERTIES
@given(with_comments())
def test_stripping_twice_changes_nothing(source: str) -> None:
    once = strip_suppressions(source)

    assert strip_suppressions(once) == once
