"""remmi stands on its own: it imports only the standard library, itself, and
the libraries its pyproject.toml declares (base and extras), so it has no
interface and depends on none of the libraries built on it.

An allowlist rather than a list of forbidden libraries: whatever library
someone might reach for, if remmi doesn't declare it, remmi can't import it,
and nothing built on remmi needs naming here. Imports through
`importlib.import_module()` count too, when given a name in the call itself.
(MbdrEmbedder imports mbdr's client from a list of names, installed
separately: a client of a service, not a dependency.)
"""

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "remmi"

# Libraries remmi imports that come with a declared one, each with the
# dependency that guarantees it.
INCLUDED_WITH = {
    "lxml": "trafilatura",  # its recovering parser, for broken feeds
}


def declared_imports():
    """The import names of every dependency in pyproject.toml."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    requirements = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        requirements += extra
    return {
        re.match(r"[A-Za-z0-9_.-]+", requirement).group(0).lower().replace("-", "_")
        for requirement in requirements
    }


def imported_modules(path):
    """Every module a file imports: by import statement, or by a name given
    to import_module()."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", None))
            == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            yield node.args[0].value


def test_remmi_imports_only_what_it_declares():
    declared = declared_imports()
    allowed = (
        declared
        | {"remmi"}
        | {
            library
            for library, dependency in INCLUDED_WITH.items()
            if dependency in declared
        }
    )
    undeclared = sorted(
        f"{path.relative_to(SOURCE)}: {module}"
        for path in SOURCE.rglob("*.py")
        for module in imported_modules(path)
        if module.split(".")[0] not in allowed
        and module.split(".")[0] not in sys.stdlib_module_names
    )
    assert not undeclared, f"remmi imports what it doesn't declare: {undeclared}"


def test_an_undeclared_library_is_caught(tmp_path):
    # The check itself works: a file importing a library remmi doesn't
    # declare (by statement or by name) is found.
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import json\n"
        "import some_interface_library\n"
        "importlib.import_module('another_library')\n",
    )
    modules = set(imported_modules(sample))
    assert {"json", "some_interface_library", "another_library"} <= modules
    assert "some_interface_library" not in declared_imports()
