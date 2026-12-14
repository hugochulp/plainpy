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
from itertools import pairwise, takewhile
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
COPIERS = {"cp", "ln"}  # write their destination, or a file named like each source in a destination directory
TARGET_DIRECTORY = {"-t", "--target-directory"}
COPIER_VALUES = TARGET_DIRECTORY | {"-S", "--suffix"}
IN_PLACE_EDITORS = {"sed", "gsed", "perl"}
# -i alone, after flags that take no value (-Ei, -pi, -0777 -ni), or with a backup suffix (-i.bak, --in-place=.bak)
IN_PLACE = re.compile(r"-[0-9AaElnprsuz]*i|--in-place")
# Programs that run the command after them, and their options that take the next word as a value (sudo -u root).
WRAPPER_VALUES = {
    "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U", "--user", "--group", "--chdir", "--prompt"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "xargs": {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter", "--max-args"},
    "time": {"-f", "-o", "--format", "--output"},
    "exec": {"-a"},
    "command": set(),
    "nohup": set(),
}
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
    return Path(word).name in WRAPPER_VALUES or word.startswith("-") or "=" in word or word[:1].isdigit()


def unwrapped(words: list[str]) -> list[str]:
    """The command a simple command runs, without the wrappers in front of it (env A=1, timeout -s KILL 10)."""
    takes_value: set[str] = set()
    i = 0
    while i < len(words) and wraps(words[i]):
        takes_value = WRAPPER_VALUES.get(Path(words[i]).name, takes_value)
        if words[i] in takes_value:
            i += 1

        i += 1

    return words[i:]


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


def target_directory(args: list[str]) -> str | None:
    """The directory of `cp -t DIR` or `--target-directory=DIR`."""
    named = (after for flag, after in pairwise(args) if flag in TARGET_DIRECTORY)
    joined = (arg.partition("=")[2] for arg in args if arg.startswith("--target-directory="))
    return next(named, next(joined, None))


def without_redirections(words: list[str]) -> list[str]:
    """A simple command's words without its redirections (`> log`, `2>&1`), whose targets are checked on their own.
    The only operators left in a simple command are redirections."""
    kept: list[str] = []
    redirected = False
    for word in words:
        if is_operator(word) and kept and kept[-1].isdigit():  # the 2 of 2>&1
            kept.pop()

        if not is_operator(word) and not redirected:
            kept.append(word)

        redirected = is_operator(word)

    return kept


def copied_to(args: list[str]) -> list[str]:
    """The files cp or ln write: the destination, or a file named like each source in a destination directory.
    A directory outside the project (`/tmp/`, `~/old`, `../other`) holds none of its config."""
    sources = [arg for flag, arg in pairwise(["", *args]) if not arg.startswith("-") and flag not in COPIER_VALUES]
    directory = target_directory(args)
    if directory is None and len(sources) > 1:  # the last operand is the destination
        *sources, directory = sources
        if len(sources) == 1 and not directory.endswith("/") and not Path(directory).is_dir():
            return [directory]  # a file, not a directory

    if directory is None:  # `ln -s path/ruff.toml` links it into the current directory
        directory = "."

    if directory.startswith(("/", "~", "..")):
        return []

    return sources


def written_files(words: list[str]) -> list[str]:
    """Config files a simple command writes: `sed -i`, `perl -i`, tee, mv, cp, rm, ..."""
    program, args = Path(words[0]).name, without_redirections(words[1:])
    in_place = program in IN_PLACE_EDITORS and any(IN_PLACE.match(arg) for arg in args)
    if program in COPIERS:
        targets = copied_to(args)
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
    # A bare `env` or `sudo -v` runs nothing.
    commands = [run for words in split_commands(tokens) if (run := unwrapped(words))]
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
