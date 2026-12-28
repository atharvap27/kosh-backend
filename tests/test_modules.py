"""Each module writes only its own part of the database, and uses others only through their public functions."""

import ast
import re
from pathlib import Path

KOSH = Path(__file__).parent.parent / "kosh"
MODULES = {"core", "restaurants", "identity", "kitchen", "menu", "floor", "messaging"} | {
    "customers", "orders", "billing", "payments", "cash", "printing", "stock", "staff", "promote", "counter", "guest", "ai", "assistant"}  # fmt: skip
CHANGES = re.compile(r"\b(?:insert into|update|delete from)\s+([a-z_]+)\.[a-z_]+", re.IGNORECASE)


def test_modules_write_only_their_own_tables():
    for path in KOSH.rglob("*.py"):
        module = path.relative_to(KOSH).parts[0]
        if module == "demo":
            continue  # It fills an empty restaurant.
        for schema in CHANGES.findall(path.read_text(encoding="utf-8")):
            assert schema not in MODULES or schema == module, f"{path.name} changes {schema}"


def test_modules_do_not_depend_on_what_is_above_them():
    """core knows nobody; the business modules do not know the API."""
    for path in KOSH.rglob("*.py"):
        module = path.relative_to(KOSH).parts[0]
        if module not in MODULES:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("kosh."):
                used = node.module.split(".")[1]
                assert used not in ("api", "main", "demo"), f"{path.name} uses {used}"
                assert module != "core" or used in ("core", "settings", "worker"), f"{path.name} uses {used}"
