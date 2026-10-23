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


if __name__ == "__main__":
    unittest.main()
