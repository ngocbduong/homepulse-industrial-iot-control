"""The layering rule, checked by reading the imports.

    adapters  ->  application  ->  domain          (arrows = "may import")

A modular monolith stays modular only while this holds, and nothing holds unless something checks it.
"""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
# Libraries that tie code to a delivery mechanism or a storage engine.
INFRASTRUCTURE = {"fastapi", "starlette", "sqlite3", "paho", "httpx", "uvicorn"}
FORBIDDEN = {
    "domain": {"application", "adapters", "main"} | INFRASTRUCTURE,
    "application": {"adapters", "main"} | INFRASTRUCTURE,
}


def imports_of(path: Path) -> set[str]:
    """Top-level names a module imports: third-party packages by name, and sibling layers of this app."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                found.add((node.module or "").split(".")[0])
            elif node.level == 2:   # "from ..layer import x" or "from .. import layer"
                found.update([node.module.split(".")[0]] if node.module else [alias.name for alias in node.names])
    return found


def test_inner_layers_do_not_reach_outwards() -> None:
    violations = [f"{path.relative_to(APP)} imports {name}"
                  for layer, forbidden in FORBIDDEN.items()
                  for path in sorted((APP / layer).glob("*.py"))
                  for name in sorted(imports_of(path) & forbidden)]
    assert violations == []


def test_the_checker_itself_notices_a_violation(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("from ..adapters import mqtt\nimport sqlite3\nfrom fastapi import HTTPException\n", encoding="utf-8")
    assert imports_of(bad) & FORBIDDEN["application"] == {"adapters", "sqlite3", "fastapi"}


def test_every_layer_has_modules_to_check() -> None:
    assert all(len(list((APP / layer).glob("*.py"))) > 1 for layer in ("domain", "application", "adapters"))
