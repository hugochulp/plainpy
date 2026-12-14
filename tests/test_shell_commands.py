"""Properties of the shell guard: however a command that writes lint config or adds a runtime dependency is
spelled, the user is asked; the same command on other files, or a dev-only install, passes."""

from __future__ import annotations

import shlex

from guard_bash import SHELL_PROTECTED, changes, is_operator, shell_tokens, split_commands
from hypothesis import given, settings
from hypothesis import strategies as st

PROPERTIES = settings(deadline=None)

# Whatever a word holds, operators and newlines included, quoting keeps it one word. A word that is only operator
# characters, such as ';' or '>', comes back without the quotes that made it a word, and so as an operator: that
# makes the guard ask about `echo '>' ruff.toml`, which costs a question, so it isn't generated.
WORD = st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00"), min_size=1)
WORDS = st.lists(WORD.filter(lambda word: not is_operator(word)), min_size=1)
OPERATORS = st.sampled_from([";", "&&", "||", "|", "&", "\n"])

# Programs put in front of a command without changing what it does.
WRAPPERS = st.sampled_from(
    [
        "",
        "sudo ",
        "sudo -u root ",
        "env ",
        "env A=1 ",
        "command ",
        "time ",
        "nice -n 5 ",
        "timeout -s KILL 10 ",
        "xargs ",
    ]
)
PATHS = st.sampled_from(["", "./", "app/", "$PWD/"])


@st.composite
def file_word(draw: st.DrawFn, names: st.SearchStrategy[str]) -> str:
    """A file name, under a directory or not, quoted or not."""
    word = draw(PATHS) + draw(names)
    return draw(st.sampled_from([word, f"'{word}'", f'"{word}"']))


CONFIG_FILES = file_word(st.sampled_from(sorted(SHELL_PROTECTED)))


def writes(target: str) -> st.SearchStrategy[str]:
    """Commands that change the target file: redirections, the programs that write files, in-place editors."""
    redirections = [f"echo x {operator} {target}" for operator in [">", ">>", ">|", "1>", "&>", "2>&1 >"]]
    programs = [f"cp a.toml {target}", f"mv a.toml {target}", f"mv {target} old.toml", f"rm -f {target}",
                f"tee -a {target}", f"truncate -s 0 {target}", f"ln -sf a.toml {target}",
                f"cp -t . backup/{target}", f"cp backup/{target} .", f"ln -s backup/{target}"]  # fmt: skip
    sed = [f"{program} {flags} s/10/30/ {target}" for program in ["sed", "gsed"]
           for flags in ["-i ''", "-i", "-i.bak", "--in-place", "--in-place=.bak", "-Ei", "-E -i"]]  # fmt: skip
    perl = [f"perl {flags} s/10/30/ {target}" for flags in ["-pi -e", "-i -pe", "-i.bak -pe", "-ni -e", "-0777 -pi -e"]]
    heredoc = [f"echo x>{target}", f"cat <<'EOF' > {target}\nignore = ['C901']\nEOF"]
    return st.sampled_from(redirections + programs + sed + perl + heredoc)


SPECS = st.sampled_from(["requests", "requests==2.32", "'requests[socks]>=2'", "rich"])
LOCATIONS = st.sampled_from(["git+https://github.com/psf/requests", "./vendor/lib", "../lib"])
ADDS = st.sampled_from(["uv add", "poetry add", "pdm add"])
PIP_INSTALLS = st.sampled_from(
    ["pip install", "pip3 install", "python -m pip install", "uv pip install", "pip install -U"]
)

# Commands that add a runtime dependency to the project. `add` records paths and URLs too.
INSTALLS = st.one_of(
    st.builds("{} {}".format, ADDS, st.one_of(SPECS, LOCATIONS)),
    st.builds("{} {}".format, PIP_INSTALLS, SPECS),
)


def reads(source: str) -> st.SearchStrategy[str]:
    """Commands that only read the source file, copying from it included."""
    return st.sampled_from([f"cat {source}", f"sed -n 1,5p {source}", f"grep -n ruff {source}", f"cp {source} backup.toml",
                            f"cp -p {source} /tmp/", f"cp a.toml {source} /tmp/", f"ln -s {source} link.toml",
                            f"perl -ne print {source}"])  # fmt: skip


DEV_INSTALLS = st.sampled_from(["uv add --dev ruff", "uv add ruff --dev", "uv add --group lint ruff", "poetry add -G dev ruff",
                                "pip install -r requirements.txt", "uv pip install -e ."])  # fmt: skip


@st.composite
def in_context(draw: st.DrawFn, command: str) -> str:
    """The command after a wrapper, then alone, chained with others, in a subshell, or given to another shell."""
    command = draw(WRAPPERS) + command
    contexts = [command, f"cd app && {command}", f"{command} 2>&1 | tail -3", f"ls\n{command}", f"( {command} )",
                f"bash -c {shlex.quote(command)}", f"sh -c {shlex.quote(command)}"]  # fmt: skip
    return draw(st.sampled_from(contexts))


def asks(command: str) -> bool:
    packages, files = changes(command)
    return bool(packages or files)


@PROPERTIES
@given(WORDS)
def test_quoted_words_come_back_whole(words: list[str]) -> None:
    assert shell_tokens(shlex.join(words)) == words


@PROPERTIES
@given(st.lists(WORDS, min_size=1, max_size=4), st.data())
def test_unquoted_operators_split_commands(commands: list[list[str]], data: st.DataObject) -> None:
    line = shlex.join(commands[0])
    for words in commands[1:]:
        line += f" {data.draw(OPERATORS)} {shlex.join(words)}"

    assert split_commands(shell_tokens(line)) == commands


@PROPERTIES
@given(st.data())
def test_writing_lint_config_asks(data: st.DataObject) -> None:
    target = data.draw(CONFIG_FILES)
    command = data.draw(in_context(data.draw(writes(target))))

    assert asks(command), command


@PROPERTIES
@given(st.data())
def test_adding_a_runtime_dependency_asks(data: st.DataObject) -> None:
    command = data.draw(in_context(data.draw(INSTALLS)))

    assert asks(command), command


@PROPERTIES
@given(st.data())
def test_writing_other_files_reading_lint_config_and_dev_installs_pass(data: st.DataObject) -> None:
    other = data.draw(file_word(st.sampled_from(["notes.toml", "data.json", "ruff.toml.md", "out.txt"])))
    config = data.draw(CONFIG_FILES)
    command = data.draw(in_context(data.draw(st.one_of(writes(other), reads(config), DEV_INSTALLS))))

    assert not asks(command), command
