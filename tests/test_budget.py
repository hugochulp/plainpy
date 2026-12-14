"""Properties of the statement count a change's budget is measured in: layout costs nothing."""

from __future__ import annotations

import ast
from pathlib import Path

from budget import BODIES, statements
from hypothesis import given, settings
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parent.parent
SOURCES = [*REPO.glob("scripts/**/*.py"), *REPO.glob("dev/*.py"), *REPO.glob("evals/*.py"), *REPO.glob("tests/*.py")]
CORPUS = [path.read_text(encoding="utf-8") for path in sorted(SOURCES)]
PROPERTIES = settings(deadline=None)


@PROPERTIES
@given(st.sampled_from(CORPUS))
def test_relaying_out_a_file_changes_no_count(source: str) -> None:
    """ast.unparse drops comments and blank lines, rewraps lines and changes parentheses and quotes."""
    assert statements(ast.unparse(ast.parse(source))) == statements(source)


@PROPERTIES
@given(st.sampled_from(CORPUS))
def test_every_statement_counts_once(source: str) -> None:
    nodes = [
        node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.stmt | ast.excepthandler | ast.match_case)
    ]

    assert statements(source).total() == len(nodes)


@PROPERTIES
@given(st.sampled_from(CORPUS), st.data())
def test_changing_one_statement_costs_one_wherever_it_is_nested(source: str, data: st.DataObject) -> None:
    tree = ast.parse(source)
    blocks: list[list[ast.AST]] = [
        block for node in ast.walk(tree) for field in BODIES if isinstance(block := getattr(node, field, None), list)
    ]
    places = [(block, i) for block in blocks for i, node in enumerate(block) if isinstance(node, ast.Assign | ast.Expr)]
    block, i = data.draw(st.sampled_from(places))
    block[i] = ast.Pass()

    before, after = statements(source), statements(ast.unparse(tree))

    assert (before - after).total() == 1
    assert (after - before).total() == 1
