"""Every import of a drumscribe module resolves, including the ones inside functions (they only fail when the
function runs, e.g. a POST endpoint after code moved between packages)."""

import ast
import importlib
import importlib.util
import unittest
from pathlib import Path

import drumscribe

PKG = Path(drumscribe.__file__).parent


class ImportsTest(unittest.TestCase):
    def test_all_imports_resolve(self):
        problems = []
        for p in sorted(PKG.rglob("*.py")):
            mod = ".".join(p.relative_to(PKG.parent).with_suffix("").parts)
            pkg = mod[: -len(".__init__")] if p.name == "__init__.py" else mod.rsplit(".", 1)[0]
            for node in ast.walk(ast.parse(p.read_text())):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level:
                    base = importlib.util.resolve_name("." * node.level + (node.module or ""), pkg)
                elif node.module and node.module.startswith("drumscribe"):
                    base = node.module
                else:
                    continue
                try:
                    m = importlib.import_module(base)
                except ImportError as e:
                    problems.append(f"{p.relative_to(PKG)}:{node.lineno}: {e}")
                    continue
                for a in node.names:
                    if a.name != "*" and not hasattr(m, a.name):
                        try:
                            importlib.import_module(f"{base}.{a.name}")
                        except ImportError:
                            problems.append(f"{p.relative_to(PKG)}:{node.lineno}: {base} has no {a.name}")
        self.assertEqual(problems, [])

    def test_layers(self):
        """core knows no part and no UI; a part knows no UI except its routes (api.py, mounted by ui/server.py). The
        exceptions core has, on purpose, are listed here (docs/architecture.md): a new one has to be added here."""
        allowed = {
            # the constant-tempo grid is fitted on kick / snare hits; the drum steps' runners (inside functions)
            ("core/tempo.py", "parts"), ("core/steps.py", "parts"),
        }
        problems = []
        for p in sorted(PKG.rglob("*.py")):
            rel = p.relative_to(PKG).as_posix()
            layer = rel.split("/")[0]
            mod = ".".join(p.relative_to(PKG.parent).with_suffix("").parts)
            pkg = mod[: -len(".__init__")] if p.name == "__init__.py" else mod.rsplit(".", 1)[0]
            tree = ast.parse(p.read_text())
            typing_only = {id(n) for node in ast.walk(tree) if isinstance(node, ast.If)
                           and getattr(node.test, "id", None) == "TYPE_CHECKING" for n in ast.walk(node)}
            for node in ast.walk(tree):
                if id(node) in typing_only:
                    continue
                if isinstance(node, ast.ImportFrom):
                    names = [importlib.util.resolve_name("." * node.level + (node.module or ""), pkg) if node.level
                             else node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    continue
                for name in names:
                    parts = name.split(".")
                    if parts[0] != "drumscribe" or len(parts) < 2:
                        continue
                    target = parts[1]
                    bad = (layer == "core" and target in ("parts", "ui")) or (
                        layer == "parts" and target == "ui" and p.name != "api.py")
                    if bad and (rel, target) not in allowed:
                        problems.append(f"{rel}:{node.lineno} imports {name}")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
