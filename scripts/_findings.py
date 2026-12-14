"""Findings shared by the per-edit and finish checks: fingerprints, base comparison, report lines.

A finding is "new" unless the same one existed at the base revision: same rule, file,
enclosing function and line text. A size or complexity finding carries a number and is
new only if that number went up.
"""

from __future__ import annotations

import ast
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

MAX_ROWS_LISTED = 6
SHORT_MESSAGE = 40

COMPLEXITY_HINT = (
    "make it simpler, not just shorter: early returns, guard clauses, a named function for a step that "
    "does real work (one caller is fine), split only where you can describe the step without saying "
    '"part of". Keep every error case the input can trigger. Do not cut the function at an arbitrary '
    "point, hide branches in lambdas, add flag arguments or pack conditions into one line. If the plain "
    "code is still over the limit, keep it whole and put `# noqa: C901 -- <why>` (CPX001: "
    "`# noqa: complexipy -- <why>`) on its `def` line."
)
HINTS = {
    "CPX001": COMPLEXITY_HINT,
    "C901": COMPLEXITY_HINT,
    "PLR0913": "remove parameters callers never vary. Do not bundle them into a config class.",
    "PLR0917": "remove parameters callers never vary, or make the rest keyword-only.",
    "PLR0915": "remove what the task does not need, then move a step with a name of its own into a function.",
    "F401": "delete imports nothing uses.",
    "RUF100": "remove the codes it names as unused, and the comment if no code is left. Suppress only what a check reports.",
    "SLP001": "use the one implementation directly; add an interface when a second implementation exists.",
    "SLP002": "turn the class into a function (or module-level functions). Do not add methods to pass the check.",
    "SLP004": "call the wrapped function directly and delete the wrapper.",
    "SLP005": "inline the helper where it is used, unless the name explains something the code can't.",
    "SLP006": "merge classes or use functions and dataclasses; if each class is needed, tell the user why.",
    "SLP003": "a Pydantic model nothing validates, dumps or hands to I/O: use a dataclass or plain values. If it mirrors a wire format, allow it with a reason.",
    "SLP007": "drop the option and use its default value inline.",
    "SLP008": "write the real body, or delete the function. Do not return a dummy value.",
    "SLP009": "delete the check: the types already guarantee it.",
    "SLP010": "move functions next to their callers and make helpers private. Do not rename the module to dodge this.",
    "SLP011": "raise built-in exceptions with a clear message; add a class only when a caller catches it.",
    "SLP012": "write the cases out (an if/elif or match, or named functions) so the complexity checks see them.",
    "R0902": "a class holding this many attributes is doing too much; drop what the task does not need.",
    "R0901": "flatten the inheritance; prefer composition or plain functions.",
    "R0801": "keep one copy of the duplicated code, next to its callers.",
}


class ToolError(Exception):
    pass


Key = tuple[str, ...]


@dataclass(frozen=True)
class Finding:
    rule: str
    line: int
    message: str
    scope: str
    text: str
    value: int | None = None
    file: str = ""

    @property
    def key(self) -> Key:
        if self.value is not None:
            return (self.rule, self.file, self.scope)
        return (self.rule, self.file, self.scope, self.text)

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}" if self.line > 0 else self.file


def run_tool(
    args: list[str], cwd: Path, stdin: str | None = None, *, timeout: float
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args, cwd=cwd, input=stdin, capture_output=True, text=True, errors="replace", check=False, timeout=timeout
        )
    except FileNotFoundError as err:
        raise ToolError(f"could not start {args[0]} (is uv installed?)") from err
    except subprocess.TimeoutExpired as err:
        raise ToolError(f"{Path(args[0]).name} timed out after {timeout:.0f} s") from err


def is_test_file(path: Path) -> bool:
    name = path.name
    in_tests_dir = "tests" in path.parts or "test" in path.parts
    return in_tests_dir or name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


@cache  # the finish check locates many findings in the same file
def scope_spans(source: str) -> list[tuple[int, int, str]]:
    """(first line, last line, qualified name) for every function and class."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    spans: list[tuple[int, int, str]] = []
    pending: list[tuple[ast.AST, str]] = [(tree, "")]
    while pending:
        node, prefix = pending.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = f"{prefix}{child.name}"
                first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                spans.append((first, child.end_lineno or child.lineno, name))
                pending.append((child, f"{name}."))
            else:
                pending.append((child, prefix))
    return spans


def scope_of(line: int, spans: list[tuple[int, int, str]]) -> str:
    enclosing = [span for span in spans if span[0] <= line <= span[1]]
    return max(enclosing)[2] if enclosing else "<module>"


def source_lines(source: str) -> list[str]:
    """The lines as Python and the tools number them, at \\n, \\r\\n and \\r: str.splitlines also breaks at
    form feeds, U+2028 and other characters, so every line after one would get the wrong number."""
    return source.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def located(source: str, line: int) -> tuple[str, str]:
    """(enclosing function or class, stripped line text) for a 1-based line."""
    lines = source_lines(source)
    text = lines[line - 1].strip() if 0 < line <= len(lines) else ""
    return scope_of(line, scope_spans(source)), text


def values_by_key(findings: list[Finding]) -> defaultdict[Key, Counter[int]]:
    """The values of the findings that carry one, under their keys."""
    found: defaultdict[Key, Counter[int]] = defaultdict(Counter)
    for finding in findings:
        if finding.value is not None:
            found[finding.key][finding.value] += 1

    return found


def is_new(finding: Finding, base_counts: Counter[Key], new_values: Counter[tuple[Key, int]]) -> bool:
    if finding.value is not None:
        pair = (finding.key, finding.value)
        if new_values[pair] > 0:
            new_values[pair] -= 1
            return True

        return False

    if base_counts[finding.key] > 0:
        base_counts[finding.key] -= 1
        return False

    return True


def new_findings(current: list[Finding], base: list[Finding]) -> list[Finding]:
    """The current findings that weren't at the base. Findings with a value that share a key, such as a getter and
    a setter both over the complexity limit, can't be told apart: a value the base has too is unchanged, and the
    rest are paired highest first, each new if it is higher than its partner or has none."""
    base_counts = Counter(f.key for f in base if f.value is None)
    base_values = values_by_key(base)
    new_values: Counter[tuple[Key, int]] = Counter()
    for key, values in values_by_key(current).items():
        changed = sorted((values - base_values[key]).elements(), reverse=True)
        partners = sorted((base_values[key] - values).elements(), reverse=True)
        rose = [value for i, value in enumerate(changed) if i >= len(partners) or value > partners[i]]
        new_values.update((key, value) for value in rose)

    return [f for f in current if is_new(f, base_counts, new_values)]


def group_line(group: list[Finding]) -> str:
    """One line per file and rule: `path:12 RULE msg`, or `path RULE x3 at lines 4, 9, 15: msg`.
    Short messages that differ (names, mostly) are all listed; long ones show the first."""
    first = group[0]
    rows = sorted({f.line for f in group if f.line > 0})
    messages = list(dict.fromkeys(f.message for f in group))
    if not rows:  # whole-file findings, e.g. duplicate code or a dependency: list each message
        shown = "; ".join(messages[:MAX_ROWS_LISTED]) + ("; ..." if len(messages) > MAX_ROWS_LISTED else "")
        return f"{first.location} {first.rule} {shown}".strip()
    if len(group) == 1:
        return f"{first.location} {first.rule} {first.message}".strip()
    listed = ", ".join(str(row) for row in rows[:MAX_ROWS_LISTED])
    more = ", ..." if len(rows) > MAX_ROWS_LISTED else ""
    where = f"line{'s' if len(rows) > 1 else ''} {listed}{more}"
    short = all(len(m) <= SHORT_MESSAGE for m in messages)
    shown = ", ".join(messages[:MAX_ROWS_LISTED]) if short else first.message
    return f"{first.file} {first.rule} x{len(group)} at {where}: {shown}"


def finding_lines(findings: list[Finding]) -> list[str]:
    """Size and complexity findings one per function, first; other rules grouped per file."""
    ordered = sorted(findings, key=lambda f: (f.value is None, f.file, f.line))
    lines = [f"{f.location} {f.rule} {f.message}".rstrip() for f in ordered if f.value is not None]
    groups: dict[tuple[str, str], list[Finding]] = {}
    for finding in ordered:
        if finding.value is None:
            groups.setdefault((finding.file, finding.rule), []).append(finding)
    return lines + [group_line(group) for group in groups.values()]


def hint_lines(findings: list[Finding]) -> list[str]:
    """Each fix hint once, with the rules it applies to."""
    rules_by_hint: dict[str, list[str]] = {}
    for finding in sorted(findings, key=lambda f: (f.file, f.line)):
        hint = HINTS.get(finding.rule)
        if hint is not None and finding.rule not in rules_by_hint.setdefault(hint, []):
            rules_by_hint[hint].append(finding.rule)
    return [f"- {', '.join(rules)}: {hint}" for hint, rules in rules_by_hint.items()]
