"""Full class names for slopcheck, so two classes that share a short name are never mixed up.

A class's id is its module and its `__qualname__`: `pkg.a.Outer.Inner`. Base classes are
followed through imports and re-exports, and a module can be named by any unique tail of its
path (`pkg.a` for `src/pkg/a.py`). A base that can't be followed keeps its short name, which
stands for every project class of that name: a rule may then miss a finding, never report a wrong one.
"""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from pathlib import Path
from typing import cast

Function = ast.FunctionDef | ast.AsyncFunctionDef
MAX_HOPS = 20  # re-exports never chain this far; it also ends import cycles
BLOCKS = ("body", "handlers", "orelse", "finalbody", "cases")  # the fields that hold statements, in source order


def dotted(*parts: str | None) -> str:
    return ".".join(filter(None, parts))


def name_of(node: ast.expr) -> str:
    """`Protocol` for `Protocol`, `typing.Protocol` and `Protocol[T]`."""
    if isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return path_of(node)


def path_of(node: ast.expr) -> str:
    """`a.b.C` for `a.b.C` and `a.b.C[T]`, and "" for anything else.

    A loop, as a long chain would overflow recursion."""
    if isinstance(node, ast.Subscript):
        node = node.value

    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        node, parts = node.value, [node.attr, *parts]

    return dotted(node.id, *parts) if isinstance(node, ast.Name) else ""


def qualnames(tree: ast.Module) -> dict[ast.AST, str]:
    """`__qualname__` of each class and function (`Outer.Inner`, `make.<locals>.Impl`) and the
    scope of each import, in source order. Only statements are walked: these are never expressions."""
    names: dict[ast.AST, str] = {}
    todo: list[tuple[ast.AST, str]] = [(tree, "")]
    while todo:
        node, prefix = todo.pop()
        if isinstance(node, ast.ClassDef | Function):
            names[node] = prefix + node.name
            separator = ".<locals>." if isinstance(node, Function) else "."
            prefix = names[node] + separator
        elif isinstance(node, ast.Import | ast.ImportFrom):
            names[node] = prefix

        # Pushed in reverse, so they pop in source order.
        for field in reversed(BLOCKS):
            children = cast("list[ast.AST]", getattr(node, field, []))
            todo += [(child, prefix) for child in reversed(children)]

    return names


def class_defs(names: dict[ast.AST, str]) -> list[ast.ClassDef]:
    """The classes among `qualnames`: every class at any depth, in source order."""
    return [node for node in names if isinstance(node, ast.ClassDef)]


def module_of(path: str) -> str:
    """`pkg.a` for `pkg/a.py`, `pkg` for `pkg/__init__.py` (but `__init__` at the root)."""
    parts = Path(path).with_suffix("").parts
    if parts[-1] == "__init__" and len(parts) > 1:
        parts = parts[:-1]
    return dotted(*parts)


def imported(path: str, names: dict[ast.AST, str]) -> list[tuple[str, str]]:
    """Each imported name, under its scope, and what it stands for: `("f.<locals>.Base", "pkg.a.Store")`.
    `import a.b` needs no entry, since `a.b.X` already names `X` in full."""
    package = Path(path).parent.parts
    bound: list[tuple[str, str]] = []
    for node, scope in names.items():
        if isinstance(node, ast.Import):
            bound += [(scope + alias.asname, alias.name) for alias in node.names if alias.asname]

        elif isinstance(node, ast.ImportFrom):
            source: tuple[str, ...] = ()
            if node.level:  # relative: each dot past the first climbs one package
                source = package[: max(0, len(package) + 1 - node.level)]

            for alias in node.names:
                bound.append((scope + (alias.asname or alias.name), dotted(*source, node.module, alias.name)))

    return bound


def follow(name: str, table: dict[str, str]) -> str:
    """`name` with the longest dotted prefix `table` knows replaced by what it stands for: `src.pkg.b.B` for `pkg.b.B`
    when `table` maps the module tail `pkg.b` to `src.pkg.b`."""
    parts = name.split(".")
    prefixes = (dotted(*parts[:cut]) for cut in range(len(parts), 0, -1))
    head = next((prefix for prefix in prefixes if prefix in table), "")
    if not head:
        return name

    return dotted(table[head], name[len(head) + 1 :])


def resolve(name: str, table: dict[str, str]) -> str | None:
    """The id of the project class a full dotted name names. `table` maps each class id and
    module to itself, and each import and unique module tail to what it stands for."""
    for _ in range(MAX_HOPS):
        followed = follow(name, table)
        if followed == name:  # nothing left to follow
            return name if name in table else None

        name = followed

    return None


def ancestors(start: str, parents: dict[str, set[str]]) -> set[str]:
    """Everything above `start`, through any number of levels: every base above a class, or every name an import
    binding was imported from, through re-exports."""
    seen: set[str] = set()
    todo = [start]
    while todo:
        for base in parents.get(todo.pop(), set()) - seen:
            seen.add(base)
            todo.append(base)
    return seen


def candidates(name: str, scopes: list[str], rebound: set[str]) -> list[str]:
    """The full names a base may be, from its innermost scope out. Nothing for a base with no name, such as `make()`,
    which would name the module itself, or one that a scope it's looked up in both imports and defines."""
    first = name.partition(".")[0]
    if not name or any(dotted(scope, first) in rebound for scope in scopes):
        return []

    return [dotted(scope, name) for scope in scopes] + [name]


def short_names(base: ast.expr, scopes: list[str], imports: dict[str, set[str]]) -> set[str]:
    """What a base that can't be followed stands for: its short name, and the last part of every name it was
    imported from, so `X` from `from pkg import A as X` stands for every class named `A` too."""
    name = path_of(base)
    if not name:
        return {name_of(base)}

    sources = {source for scope in scopes for source in ancestors(dotted(scope, name), imports)}
    return {name_of(base), *(source.rpartition(".")[2] for source in sources)}


def hierarchy(names: dict[str, dict[ast.AST, str]]) -> tuple[dict[ast.ClassDef, str], dict[str, set[str]]]:
    """Each class's id, and its ancestors: ids, and the short names of bases that couldn't be
    followed. `names` holds each file's `qualnames`."""
    modules = {path: module_of(path) for path in names}
    classes = [(cls, modules[path], names[path][cls]) for path in names for cls in class_defs(names[path])]
    ids = {cls: dotted(module, qualname) for cls, module, qualname in classes}
    known = set(ids.values())

    # A module can be named by any tail of its path that no other module's path ends in.
    tails: list[tuple[str, str]] = []
    for module in set(modules.values()):
        parts = module.split(".")
        tails += [(dotted(*parts[cut:]), module) for cut in range(1, len(parts))]
    unique = Counter(tail for tail, _ in tails)
    ambiguous = {module for module in modules.values() if unique[module]}  # another path ends in its name
    by_tail = {tail: module for tail, module in tails if unique[tail] == 1 and tail not in modules.values()}
    full_modules = by_tail | {module: module for module in modules.values()}

    # Imports, except a name imported from two places; then modules and classes, which win over a re-export.
    bindings = [(dotted(modules[path], k), v) for path in names for k, v in imported(path, names[path])]
    bound = Counter(k for k, _ in set(bindings))
    table = by_tail | {k: v for k, v in bindings if bound[k] == 1}
    table |= {name: name for name in [*modules.values(), *known]}

    # Every import, even a name imported from two places, for the short names of a base that can't be followed.
    imports: defaultdict[str, set[str]] = defaultdict(set)
    for name, meaning in bindings:
        imports[name].add(follow(meaning, full_modules))  # keyed like `imports` itself, as `src.pkg.b.B`

    # A name both imported and defined as a class in one scope means, in that scope, one class before the class
    # statement and another after it. Statements aren't read in order, so a base looked up there isn't followed.
    rebound = imports.keys() & known

    parents: defaultdict[str, set[str]] = defaultdict(set)
    for cls, module, qualname in classes:
        parents[cls.name].add(ids[cls])  # an unfollowed base's short name stands for every class of that name

        # Python looks for a base in the class's own scope, then in each enclosing function, then the module.
        enclosing = qualname.split(".")[:-1]
        depth = len(enclosing)
        cuts = [cut for cut in range(depth, -1, -1) if cut in (0, depth) or enclosing[cut - 1] == "<locals>"]
        scopes = [dotted(module, *enclosing[:cut]) for cut in cuts]
        others = tuple(f"{other}." for other in ambiguous - {module})

        for base in cls.bases:
            looked_up = candidates(path_of(base), scopes, rebound)
            found = [r for n in looked_up if (r := resolve(n, table)) in known and not r.startswith(others)]
            parent = next((r for r in found if r != ids[cls]), None)  # never the class itself
            if parent:
                parents[ids[cls]].add(parent)
            else:
                parents[ids[cls]] |= short_names(base, scopes, imports)

    # A short name stands for every class of that name, this one included: never its own ancestor.
    ancestry = {class_id: ancestors(class_id, parents) - {"", "object", class_id} for class_id in ids.values()}
    return ids, ancestry
