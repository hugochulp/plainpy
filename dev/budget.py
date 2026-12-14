"""Count a change in statements, the unit line budgets use.

Statements are compared as Python parses them, so layout costs nothing: blank lines, comments, line breaks,
parentheses that change no meaning, trailing commas and quote style. The count doesn't reward packing code.
Compares each changed Python file at <base> (default HEAD) with the working tree, untracked files included."""

import ast
import copy
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

BODIES = ("body", "orelse", "finalbody", "handlers", "cases")  # the fields that hold nested statements


def statements(source: str) -> Counter[str]:
    """Each statement's syntax tree without the statements nested in it, so a change to an `if` block's body
    counts once, in the body. An `except` or `case` clause counts as a statement of its own."""
    try:
        # a UTF-8 byte-order mark is valid at the start of a file, but ast.parse refuses it in a string
        tree = ast.parse(source.removeprefix("\ufeff"))
    except (SyntaxError, ValueError):  # not valid Python: one statement per non-blank line
        return Counter(line.strip() for line in source.splitlines() if line.strip())

    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt | ast.excepthandler | ast.match_case):
            header = copy.copy(node)
            for field in BODIES:
                if hasattr(header, field):
                    setattr(header, field, [])

            found[ast.dump(header)] += 1

    return found


def git(*args: str, check: bool = True) -> str:
    """Git's output. A failing command ends the script with git's message, unless `check` is off."""
    done = subprocess.run(["git", *args], capture_output=True, encoding="utf-8", errors="replace", check=False)
    if check and done.returncode:
        sys.exit(done.stderr.strip())

    return done.stdout


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    os.chdir(git("rev-parse", "--show-toplevel").strip())  # git prints paths from the top

    # NUL-separated, so paths with spaces or non-ASCII names come through; a rename is a removal and an addition.
    tracked = git("diff", "--name-only", "--no-renames", "-z", base, "--", "*.py")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z", "--", "*.py")
    changed = set((tracked + untracked).split("\0")) - {""}

    total_added = total_removed = 0
    for path in sorted(changed):
        before = statements(git("show", f"{base}:{path}", check=False))  # empty for a file added since base
        file = Path(path)
        after = Counter[str]()  # gone: deleted since base
        if file.exists():
            after = statements(file.read_text(encoding="utf-8", errors="replace"))

        added, removed = (after - before).total(), (before - after).total()
        if added or removed:
            print(f"{path}: +{added} -{removed}")
        total_added += added
        total_removed += removed

    print(f"total: +{total_added} -{total_removed} statements")


if __name__ == "__main__":
    main()
