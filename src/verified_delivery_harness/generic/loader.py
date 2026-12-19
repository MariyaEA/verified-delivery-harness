"""Load a generated product's runtime from an exported commit.

Each load gets a unique package name, so two versions (or a product and a
mutant) run side by side in one process. The digest covers every runtime
file and the mold; activation refuses a tree whose digest changed after
examination.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

FILES = ("__init__.py", "expr.py", "spec.py", "engine.py", "mold.json", "catalog.json")


def digest(root: Path) -> str:
    h = hashlib.sha256()
    for name in FILES:
        path = Path(root) / "product" / name
        h.update(name.encode() + b"\0")
        h.update(path.read_bytes() if path.exists() else b"<missing>")
    return h.hexdigest()


class Product:
    def __init__(self, package, root: Path, digest_value: str):
        self.package = package
        self.root = root
        self.digest = digest_value
        self.engine = sys.modules[f"{package}.engine"]
        self.spec = sys.modules[f"{package}.spec"]
        self.mold_data = json.loads((root / "product" / "mold.json").read_text())
        self.mold = self.spec.Mold.model_validate(self.mold_data)
        self.catalog = json.loads((root / "product" / "catalog.json").read_text())


def load(root: Path, tag: str) -> Product:
    root = Path(root).resolve()
    value = digest(root)
    package = f"vdh_product_{tag}_{value[:12]}"
    if package not in sys.modules:
        init = root / "product" / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            package, init, submodule_search_locations=[str(root / "product")]
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[package] = module
        spec.loader.exec_module(module)
        for name in ("expr", "spec", "engine"):
            importlib.import_module(f"{package}.{name}")
    return Product(package, root, value)
