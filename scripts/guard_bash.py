# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""PreToolUse hook on Bash: ask the user before Claude adds a runtime dependency
or writes to lint config through the shell.

Dev-only installs (`uv add --dev`, `--group`, ...) and installs from existing
requirement files (`pip install -r ...`, `pip install -e .`) pass. Anything
this hook doesn't recognise passes too: it never denies on its own.
"""

from __future__ import annotations

import re
import shlex
from itertools import dropwhile, pairwise, takewhile
from pathlib import Path

from _common import CONFIG_FILES, dependencies_allowed, pre_tool_decision, read_hook_input

INSTALLERS = {
    ("uv", "add"), ("poetry", "add"), ("pdm", "add"), ("pip", "install"),
    ("pip3", "install"), ("conda", "install"), ("mamba", "install"),
}  # fmt: skip
DEV_FLAGS = {"--dev", "-D", "-d", "--group", "-G", "--optional"}
FLAGS_WITH_VALUE = {
    "-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url",
    "--extra-index-url", "--index", "--group", "-G", "--optional", "--python", "-p",
}  # fmt: skip
SHELL_PROTECTED = CONFIG_FILES | {"pyproject.toml"}
WRITERS = {"tee", "mv", "rm", "truncate"}  # write every file they name
COPIERS = {"cp", "ln"}  # write every file they name but the first, which they only read
IN_PLACE_EDITORS = {"sed", "gsed", "perl"}
# -i alone, after flags that take no value (-Ei, -pi, -0777 -ni), or with a backup suffix (-i.bak, --in-place=.bak)
IN_PLACE = re.compile(r"-[0-9AaElnprsuz]*i|--in-place")
# Programs that run the command after them, with their own options and values (env A=1, timeout 10, nice -n 5).
WRAPPERS = {"sudo", "env", "command", "time", "nice", "timeout", "xargs", "exec", "nohup"}
SHELLS = {"bash", "sh", "zsh", "dash"}
COMMAND_FLAG = re.compile(r"-[a-z]*c[a-z]*")  # -c, -lc: the next word is the command
OPERATOR_CHARS = "();<>|&\n"


def shell_tokens(command: str) -> list[str]:
    """Quote-aware words. Unquoted operators (; && | > >> ...) and newlines become their
    own tokens; quoted text, newlines inside quotes included, stays inside its word."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=OPERATOR_CHARS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return command.split()


def is_operator(token: str) -> bool:
    return bool(token) and set(token) <= set(OPERATOR_CHARS)


def is_redirect(token: str) -> bool:
    return is_operator(token) and ">" in token


def split_commands(tokens: list[str]) -> list[list[str]]:
    """Simple commands, split at ; && || | & ( ) and unquoted newlines. Redirections stay
    inside their command."""
    commands: list[list[str]] = [[]]
    for token in tokens:
        if is_operator(token) and not set(token) & set("<>"):
            commands.append([])
        else:
            commands[-1].append(token)
    return [words for words in commands if words]


def wraps(word: str) -> bool:
    """Whether a word in front of a command only runs it: a wrapper program, or one of its options or values."""
    return Path(word).name in WRAPPERS or word.startswith("-") or "=" in word or word[:1].isdigit()


def nested_command(words: list[str]) -> str | None:
    """The command a simple command hands to another shell: `bash -c '...'`, `sh -lc '...'`."""
    if Path(words[0]).name not in SHELLS:
        return None

    return next((after for word, after in pairwise(words) if COMMAND_FLAG.fullmatch(word)), None)


def is_package(word: str) -> bool:
    return not word.startswith(".") and "/" not in word


def installed_packages(words: list[str]) -> list[str]:
    """Runtime packages a simple command would add; [] if none or dev-only."""
    verb_at = next((i for i in range(len(words) - 1) if (Path(words[i]).name, words[i + 1]) in INSTALLERS), None)
    if verb_at is None:
        return []
    args = list(takewhile(lambda word: not is_operator(word), words[verb_at + 2 :]))
    if DEV_FLAGS.intersection(args):
        return []
    values = {args[i + 1] for i, arg in enumerate(args[:-1]) if arg in FLAGS_WITH_VALUE}
    named = [arg for arg in args if not arg.startswith("-") and not arg.isdigit() and arg not in values]
    if words[verb_at + 1] == "add":  # uv, poetry and pdm record a path or a URL as a dependency too
        return named

    return [arg for arg in named if is_package(arg)]


def config_name(word: str) -> str | None:
    name = Path(word).name
    return name if name in SHELL_PROTECTED else None


def written_files(words: list[str]) -> list[str]:
    """Config files a simple command writes: `sed -i`, `perl -i`, tee, mv, cp, rm, ..."""
    program, args = Path(words[0]).name, words[1:]
    in_place = program in IN_PLACE_EDITORS and any(IN_PLACE.match(arg) for arg in args)
    if program in COPIERS:
        files = [arg for arg in args if not arg.startswith("-")]
        targets = files[1:]
    elif program in WRITERS or in_place:
        targets = args
    else:
        return []

    return [name for word in targets if (name := config_name(word))]


def touched_config(tokens: list[str], commands: list[list[str]]) -> list[str]:
    targets = [tokens[i + 1] for i, token in enumerate(tokens[:-1]) if is_redirect(token)]
    redirected = [name for target in targets if (name := config_name(target))]
    written = [name for words in commands for name in written_files(words)]
    return redirected + written


def changes(command: str) -> tuple[list[str], list[str]]:
    """Runtime packages added and config files written by a shell command, and by the commands it hands to a shell."""
    tokens = shell_tokens(command)
    unwrapped = [list(dropwhile(wraps, words)) for words in split_commands(tokens)]
    commands = [words for words in unwrapped if words]  # a bare `env` or `sudo -v` runs nothing
    packages = [package for words in commands for package in installed_packages(words)]
    files = touched_config(tokens, commands)
    for words in commands:
        nested = nested_command(words)
        if nested is not None:
            nested_packages, nested_files = changes(nested)
            packages += nested_packages
            files += nested_files

    return packages, sorted(set(files))


def main() -> None:
    packages, files = changes(read_hook_input().get("tool_input", {}).get("command", ""))
    if packages and not dependencies_allowed():
        pre_tool_decision("ask", f"plainpy: Claude wants to add runtime dependencies: {', '.join(packages)}. Allow it?")
        return
    if files:
        pre_tool_decision("ask", f"plainpy: this shell command may change {', '.join(files)}. Allow it?")


if __name__ == "__main__":
    main()
