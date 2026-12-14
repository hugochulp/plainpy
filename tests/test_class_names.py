"""Properties of slopcheck's class names, checked against Python itself: the `__qualname__` it compiles each class
and function with, and the `__mro__` each class has once the package that defines it is imported."""

from __future__ import annotations

import ast
import importlib
import itertools
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import CodeType

from hypothesis import given, reject, settings
from hypothesis import strategies as st
from slopcheck.classes import class_defs, hierarchy, qualnames

PROPERTIES = settings(deadline=None)
NAMES = st.sampled_from(["A", "B", "C"])
PACKAGES = itertools.count()


@st.composite
def nested(draw: st.DrawFn, depth: int = 0) -> str:
    """Classes and functions inside each other and inside if, try and match blocks."""
    indent = "    " * depth
    kinds = ["class", "def", "if", "try", "match"] if depth < 2 else ["class"]
    lines = []
    for _ in range(draw(st.integers(1, 2))):
        kind = draw(st.sampled_from(kinds))
        name = draw(NAMES)
        if kind == "class":
            body = draw(st.one_of(st.just(f"{indent}    pass\n"), nested(depth + 1)))
            lines.append(f"{indent}class {name}:\n{body}")
        elif kind == "match":
            lines.append(f"{indent}match x:\n{indent}    case 1:\n" + draw(nested(depth + 2)))
        else:
            clauses = {
                "def": [f"def {name.lower()}()"],
                "if": ["if x", "else"],
                "try": ["try", "except E", "else", "finally"],
            }
            lines += [f"{indent}{clause}:\n{draw(nested(depth + 1))}" for clause in clauses[kind]]

    return "".join(lines)


def compiled_qualnames(code: CodeType) -> dict[int, str]:
    """The `__qualname__` Python gives each class and function, by the line it starts on."""
    found: dict[int, str] = {}
    for const in code.co_consts:
        if isinstance(const, CodeType):
            found[const.co_firstlineno] = const.co_qualname
            found |= compiled_qualnames(const)

    return found


@PROPERTIES
@given(nested())
def test_qualnames_are_the_ones_python_compiles(source: str) -> None:
    names = qualnames(ast.parse(source))
    ours = {node.lineno: name for node, name in names.items() if isinstance(node, ast.ClassDef | ast.FunctionDef)}

    assert ours == compiled_qualnames(compile(source, "<generated>", "exec"))


@PROPERTIES
@given(nested())
def test_classes_come_in_source_order(source: str) -> None:
    lines = [cls.lineno for cls in class_defs(qualnames(ast.parse(source)))]

    assert lines == sorted(lines)


# The package's modules, in an order that imports each only after the ones it imports from, and how each of them
# names the others: (module, file, {earlier module: relative name}).
LAYOUT = [
    ("PKG.a", "PKG/a.py", {}),
    ("PKG.b", "PKG/b.py", {"PKG.a": ".a"}),
    ("PKG", "PKG/__init__.py", {"PKG.a": ".a", "PKG.b": ".b"}),
    ("PKG.sub.c", "PKG/sub/c.py", {"PKG.a": "..a", "PKG.b": "..b", "PKG": ".."}),
]
# A module outside the package, whose classes slopcheck can't follow: it knows them by their short names.
OUTSIDE = "class A:\n    pass\nclass B:\n    pass\nclass C:\n    pass\ndef make():\n    return A\n"
# Where a class goes in its module: `{outer}` is a class of its own, one for each, so no two classes share a name.
PLACES = {
    "module": "{header}\n    pass",
    "if": "if True:\n    {header}\n        pass",
    "try": "try:\n    {header}\n        pass\nexcept ImportError:\n    pass",
    "outer": "class {outer}:\n    {header}\n        pass",
}


@st.composite
def imports(draw: st.DrawFn, sources: dict[str, str], exported: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """(import statements, the expressions they make usable as bases) for classes from earlier modules."""
    lines: list[str] = []
    usable: list[str] = []
    for module, relative in sources.items():
        for _ in range(draw(st.integers(0, 2)) if exported[module] else 0):
            name = draw(st.sampled_from(exported[module]))
            alias = f"{name}{len(lines)}"
            parent, _, leaf = module.rpartition(".")
            forms = [(f"from {module} import {name}", name), (f"from {module} import {name} as {alias}", alias),
                     (f"from {relative} import {name}", name), (f"import {module}", f"{module}.{name}"),
                     (f"import {module} as m{len(lines)}", f"m{len(lines)}.{name}")]  # fmt: skip
            if parent:
                forms.append((f"from {parent} import {leaf}", f"{leaf}.{name}"))

            line, expression = draw(st.sampled_from(forms))
            lines.append(line)
            usable.append(expression)

    return lines, usable


@st.composite
def package(draw: st.DrawFn) -> dict[str, str]:
    """A package of a few modules whose classes subclass each other's, through every kind of import and re-export,
    in if and try blocks and nested in other classes. Every base names a class, so the package imports."""
    files = {"PKG/sub/__init__.py": ""}
    exported: dict[str, list[str]] = {}
    for module, path, sources in LAYOUT:
        lines, usable = draw(imports(sources, exported))
        exported[module] = [expression for expression in usable if "." not in expression]
        if draw(st.booleans()):
            lines += ["import PKG_outside", "from PKG_outside import make"]
            usable += ["PKG_outside.A", "PKG_outside.C", "make()"]

        # `a` in the package's __init__ is also the id of the module PKG.a.
        names = st.sampled_from(["A", "B", "C", "a"]) if module == "PKG" else NAMES
        for _ in range(draw(st.integers(1, 4))):
            name = draw(names)
            bases = draw(st.lists(st.sampled_from(usable), max_size=2, unique=True)) if usable else []
            header = f"class {name}({', '.join(bases)}):"
            place = draw(st.sampled_from(list(PLACES)))
            outer = f"Outer{len(lines)}"
            lines.append(PLACES[place].format(header=header, outer=outer))
            if place == "outer":
                usable.append(f"{outer}.{name}")
            else:
                usable.append(name)
                exported[module].append(name)

        files[path] = "\n".join(lines) + "\n"

    return files


def imported_classes(sources: dict[str, str], package_name: str) -> set[type]:
    """Every class the package defines that exists once its files are written to a directory and imported."""
    with TemporaryDirectory() as directory:
        for path, source in sources.items():
            file = Path(directory, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(source)

        sys.path.insert(0, directory)
        try:
            modules = [importlib.import_module(module.replace("PKG", package_name)) for module, _, _ in LAYOUT]
        except (TypeError, AttributeError):
            reject()  # bases no class can have in that order, or a module hidden by class `a`
        finally:
            sys.path.remove(directory)
            for module in [name for name in sys.modules if name.startswith(package_name)]:
                del sys.modules[module]

    found: set[type] = set()
    todo = [value for module in modules for value in vars(module).values()]
    while todo:
        value = todo.pop()
        if isinstance(value, type) and in_package(value, package_name) and value not in found:
            found.add(value)
            todo += [*vars(value).values(), *value.__mro__]

    return found


def in_package(cls: type, package_name: str) -> bool:
    return cls.__module__ == package_name or cls.__module__.startswith(f"{package_name}.")


def full_name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


@PROPERTIES
@given(package())
def test_ancestors_are_the_classes_python_puts_in_the_mro(files: dict[str, str]) -> None:
    package_name = f"generated{next(PACKAGES)}"
    sources: dict[str, str] = {}
    for path, source in files.items():
        sources[path.replace("PKG", package_name)] = source.replace("PKG", package_name)

    classes = imported_classes({**sources, f"{package_name}_outside.py": OUTSIDE}, package_name)

    ids, ancestry = hierarchy({path: qualnames(ast.parse(source)) for path, source in sources.items()})
    shared = Counter(ids.values())
    for cls in classes:
        class_id = full_name(cls)
        real = {full_name(base) for base in cls.__mro__[1:] if in_package(base, package_name)} - {class_id}
        found = {ancestor for ancestor in ancestry[class_id] if "." in ancestor}
        followed = found == ancestry[class_id]
        distinct = all(shared[name] == 1 for name in found | {class_id})

        # A base that can't be followed keeps its short name, which stands for every class of that name; two
        # classes with one name in one module share an id and their ancestors. Both may add ancestors, so a rule
        # misses a finding rather than report a wrong one, but they never lose one.
        assert class_id not in ancestry[class_id], cls
        assert real <= found, cls
        if followed and distinct:
            assert found == real, cls
