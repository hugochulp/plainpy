"""Count a change in statements, the unit line budgets use.

A statement is one logical line of Python: blank lines, comments and the line breaks inside a statement cost
nothing, so the count doesn't reward packing code. Compares each changed Python file at <base> (default HEAD)
with the working tree, untracked files included."""

import io
import os
import subprocess
import sys
import tokenize
from collections import Counter
from pathlib import Path

SKIPPED = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}


def statements(source: str) -> Counter[str]:
    """Each logical line, its tokens joined by single spaces, so a reformatted statement counts as unchanged."""
    found: Counter[str] = Counter()
    words: list[str] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.NEWLINE and words:
                found[" ".join(words)] += 1
                words = []
            elif token.type not in SKIPPED:
                words.append(token.string)
    except (tokenize.TokenError, SyntaxError):  # not valid Python: one statement per non-blank line
        return Counter(line.strip() for line in source.splitlines() if line.strip())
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
