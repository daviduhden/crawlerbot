"""Static checks that runtime images and Compose mounts include local modules."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_MODULES = {p.stem for p in ROOT.glob("*.py")}


def _local_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top in LOCAL_MODULES:
                    found.add(top)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".", 1)[0]
            if top in LOCAL_MODULES:
                found.add(top)
    return found


def _runtime_modules(entry: str) -> set[str]:
    """Follow local imports even when a helper moves behind another module."""
    pending = {entry}
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        seen.add(name)
        pending.update(_local_imports(ROOT / f"{name}.py") - seen)
    return seen


def _copy_tokens(dockerfile: Path) -> set[str]:
    text = dockerfile.read_text(encoding="utf-8")
    tokens: set[str] = set()
    for line in text.splitlines():
        if line.startswith("COPY "):
            tokens.update(re.findall(r"[A-Za-z0-9_]+\.py", line))
    return tokens


class PackagingTests(unittest.TestCase):
    def test_bot_image_copies_bot_imports(self):
        imports = _runtime_modules("bot") | {
            "bot",
            "community_model",
            "community_search",
            "managed_links",
            "simplex_link_parser",
            "security_utils",
            "net_utils",
            "config",
            "db",
            "i18n",
        }
        copied = _copy_tokens(ROOT / "Dockerfile")
        missing = sorted(f"{name}.py" for name in imports if f"{name}.py" not in copied)
        self.assertEqual(missing, [])

    def test_web_image_copies_web_imports(self):
        imports = _runtime_modules("web_ui") | {
            "web_ui",
            "community_model",
            "community_search",
            "managed_links",
            "simplex_link_parser",
            "security_utils",
            "config",
            "db",
            "i18n",
        }
        copied = _copy_tokens(ROOT / "Dockerfile.web")
        missing = sorted(f"{name}.py" for name in imports if f"{name}.py" not in copied)
        self.assertEqual(missing, [])

    def test_torrc_does_not_bind_wildcard(self):
        """Tor listens on loopback/internal addresses, never 0.0.0.0 on egress."""
        torrc = (ROOT / "torrc").read_text(encoding="utf-8")
        self.assertNotIn("0.0.0.0", torrc)

    def test_compose_mounts_shared_python_modules(self):
        compose = (ROOT / "podman-compose.yml").read_text(encoding="utf-8")
        shared = (
            "community_model.py",
            "community_search.py",
            "link_utils.py",
            "schema_contract.py",
            "managed_links.py",
            "simplex_link_parser.py",
            "security_utils.py",
            "config.py",
            "db.py",
            "i18n.py",
        )
        for name in shared:
            mounts = re.findall(
                rf"-\s+\./{re.escape(name)}:/app/{re.escape(name)}:ro,Z", compose
            )
            self.assertGreaterEqual(len(mounts), 3, name)


if __name__ == "__main__":
    unittest.main()
