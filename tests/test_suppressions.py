"""Properties of the edit guard: every way the tools accept to silence a check is caught, wherever it's added."""

from __future__ import annotations

import io
import tokenize
from itertools import pairwise
from pathlib import Path

from guard_edit import suppression_problems
from hypothesis import assume, given, settings
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parent.parent

# This repo's own code, as files to add comments to.
CORPUS = [path.read_text(encoding="utf-8") for path in sorted(REPO.glob("scripts/**/*.py"))]
# Code with nothing indented, which tokenize reads even when it takes a lone \r for no line ending at all.
STATEMENTS = ["import os", "x = 1", "y = f(x)", 's = "# noqa"', "z = [\n    1,\n    2,\n]", "# a comment"]
FLAT = st.lists(st.sampled_from(STATEMENTS), min_size=1, max_size=6).map(lambda lines: "\n".join(lines) + "\n")
PROPERTIES = settings(deadline=None)

SPACES = st.sampled_from(["", " ", "  "])
CODES = st.lists(st.sampled_from(["E501", "F401", "C901", "attr-defined", "reportAny"]), min_size=1, max_size=3)
REASON = " -- the generated code needs it"


@st.composite
def any_case(draw: st.DrawFn, word: str) -> str:
    """The word with each letter upper or lower case, for tools that read it either way."""
    return "".join(draw(st.sampled_from([letter.lower(), letter.upper()])) for letter in word)


def joined(before: str, separator: str, after: str = "") -> st.SearchStrategy[str]:
    """A few rule codes, between `before` and `after`."""
    return CODES.map(lambda codes: before + separator.join(codes) + after)


@st.composite
def noqa(draw: st.DrawFn) -> str:
    """Ruff and flake8: `# noqa`, then rule codes after a colon or a space."""
    codes = draw(st.one_of(st.just(""), joined(": ", ", ")))
    return "#" + draw(SPACES) + draw(any_case("noqa")) + codes


@st.composite
def coverage_pragma(draw: st.DrawFn) -> str:
    """coverage.py's default exclusion, `#\\s*(pragma|PRAGMA)[:\\s]?\\s*(no|NO)\\s*(cover|COVER)`."""
    pragma, no, cover = draw(st.sampled_from([("pragma", "no", "cover"), ("PRAGMA", "NO", "COVER")]))
    separator = draw(st.sampled_from(["", ":", " "]))
    return "#" + draw(SPACES) + pragma + separator + draw(SPACES) + no + draw(SPACES) + cover


def bracketed(prefix: str) -> st.SearchStrategy[str]:
    """`# tool: ignore`, alone or with rules in brackets."""
    return st.one_of(st.just(prefix), joined(prefix + "[", ",", "]"))


# Line-level suppressions, each in a form its tool reads, checked against the tools themselves.
LINE_LEVEL = st.one_of(
    noqa(),
    coverage_pragma(),
    bracketed("# type: ignore"),
    bracketed("# pyright: ignore"),
    bracketed("# ty: ignore"),
    bracketed("# pyrefly: ignore"),
    joined("# ruff: ignore[", ", ", "]"),
    joined("# pylint: disable=", ","),
    joined("# pylint: disable-next=", ","),
    st.just("# slopcheck: allow SLP001"),
)

# Comments that silence a whole file, a range of lines, or every rule at once.
WIDE = st.sampled_from(
    [
        "# ruff: noqa",
        "# flake8: noqa",
        "# mypy: ignore-errors",
        "# pylint: skip-file",
        "# pyright: basic",
        "# pyright: standard",
        "# pyright: reportAny=false",
        "# pyright: reportAny=warning",
        "# pyright: strict, reportAny=false",
        "# ruff: disable[E501]",
        "# pylint: disable=all",
    ]
)


@st.composite
def with_added(draw: st.DrawFn, comments: st.SearchStrategy[str]) -> tuple[str, str, list[str]]:
    """(before, after, comments): one of this repo's files or some flat code, then the same with the comments added
    at the end of a few lines. Lines end in \\n, \\r\\n or a lone \\r, which Python reads as a line ending too."""
    source = draw(st.one_of(st.sampled_from(CORPUS), FLAT))
    found = tokenize.generate_tokens(io.StringIO(source).readline)
    # The end of each line of code that has no comment yet; adding to a comment would only lengthen it.
    ends = [
        token.start
        for previous, token in pairwise(found)
        if token.type == tokenize.NEWLINE and previous.type != tokenize.COMMENT
    ]
    assume(ends)
    chosen = draw(st.lists(st.sampled_from(ends), min_size=1, max_size=3, unique=True))
    added = [draw(comments) for _ in chosen]

    lines = source.split("\n")
    for (row, column), comment in zip(chosen, added, strict=True):
        line = lines[row - 1]
        lines[row - 1] = line[:column] + "  " + comment + line[column:]

    ending = draw(st.sampled_from(["\n", "\r\n", "\r"]))
    return source.replace("\n", ending), "\n".join(lines).replace("\n", ending), added


@PROPERTIES
@given(with_added(st.one_of(LINE_LEVEL, WIDE)))
def test_a_suppression_without_a_reason_is_denied(case: tuple[str, str, list[str]]) -> None:
    before, after, added = case

    assert len(suppression_problems(before, after)) == len(added)


@PROPERTIES
@given(with_added(WIDE.map(lambda comment: comment + REASON)))
def test_a_wide_suppression_is_denied_even_with_a_reason(case: tuple[str, str, list[str]]) -> None:
    before, after, added = case

    assert len(suppression_problems(before, after)) == len(added)


@PROPERTIES
@given(st.sampled_from(CORPUS), st.one_of(LINE_LEVEL, WIDE))
def test_a_suppression_inside_a_string_is_only_text(source: str, comment: str) -> None:
    assert suppression_problems(source, source + f"NOTE = {comment!r}\n") == []
