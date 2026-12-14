"""Properties of telling new findings from the ones already at the base revision."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from _findings import Finding, new_findings
from hypothesis import given, settings
from hypothesis import strategies as st

PROPERTIES = settings(deadline=None)

# Few names, so findings often share a key: a function's getter and setter share a scope, for one.
FINDINGS = st.builds(
    Finding,
    rule=st.sampled_from(["C901", "F401"]),
    line=st.integers(1, 50),
    message=st.just("m"),
    scope=st.sampled_from(["<module>", "Shop.total"]),
    text=st.sampled_from(["import os", "x = 1"]),
    value=st.one_of(st.none(), st.integers(10, 15)),
    file=st.sampled_from(["a.py", "b.py"]),
)
TEXT_ONLY = FINDINGS.map(lambda finding: replace(finding, value=None))


@PROPERTIES
@given(st.lists(FINDINGS, max_size=8))
def test_nothing_is_new_in_unchanged_code(found: list[Finding]) -> None:
    assert new_findings(found, found) == []


@PROPERTIES
@given(st.lists(FINDINGS, max_size=8), st.data())
def test_the_order_findings_come_in_changes_nothing(found: list[Finding], data: st.DataObject) -> None:
    shuffled = data.draw(st.permutations(found))

    assert new_findings(shuffled, found) == []


@PROPERTIES
@given(st.lists(TEXT_ONLY, max_size=8), st.lists(TEXT_ONLY, max_size=8))
def test_findings_without_a_value_are_new_beyond_the_base_count(current: list[Finding], base: list[Finding]) -> None:
    new = Counter(finding.key for finding in new_findings(current, base))

    assert new == Counter(finding.key for finding in current) - Counter(finding.key for finding in base)


@PROPERTIES
@given(st.lists(FINDINGS, max_size=8), st.lists(FINDINGS, max_size=8), st.lists(FINDINGS, max_size=4))
def test_more_findings_at_the_base_never_make_more_new(
    current: list[Finding], base: list[Finding], more: list[Finding]
) -> None:
    fewer = Counter(new_findings(current, base + more))

    assert fewer <= Counter(new_findings(current, base))


@PROPERTIES
@given(st.lists(FINDINGS, max_size=8), st.integers(1, 3))
def test_values_that_went_up_make_one_new_at_least(found: list[Finding], rise: int) -> None:
    """Findings that share a key can't be told apart, so not every one that rose can be named."""
    valued = [finding for finding in found if finding.value is not None]
    worse = [replace(finding, value=value + rise) for finding in found if (value := finding.value) is not None]

    assert bool(new_findings(worse, valued)) == bool(valued)


def complexity(value: int) -> Finding:
    return Finding("C901", 3, "too complex", "Shop.total", "def total(self):", value, "shop.py")


def test_a_getter_and_setter_over_the_limit_are_told_apart_by_value() -> None:
    getter, setter = complexity(12), complexity(11)

    assert new_findings([getter, setter], [setter, getter]) == []
    assert new_findings([getter, complexity(13)], [getter, setter]) == [complexity(13)]
    assert new_findings([getter, setter, complexity(11)], [getter, setter]) == [complexity(11)]
