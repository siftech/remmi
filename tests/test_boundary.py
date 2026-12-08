"""remmi stays independent: it imports neither sifti nor any domain library.

This test enforces it wherever remmi's tests run, with no extra tools.
"""

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "remmi"
FORBIDDEN = ("sifti", "psymon", "arakni")


def test_remmi_imports_neither_interfaces_nor_domains():
    crossings = []
    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            crossings += [
                f"{path.relative_to(SOURCE)}: {module}"
                for module in modules
                if module.split(".")[0] in FORBIDDEN
            ]
    assert not crossings, f"remmi must stay independent: {sorted(crossings)}"
