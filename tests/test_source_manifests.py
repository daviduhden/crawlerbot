"""Static assertions for pinned SimpleX source manifests and build toolchain."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GHCUP_METADATA_COMMIT = "a87e777ade5764a1edffa5626b1a60b9ea63edef"


class SourceManifestTests(unittest.TestCase):
    def test_lock_manifests_are_immutable_and_compatible(self):
        chat = json.loads(
            (ROOT / "sources" / "simplex-chat.lock").read_text(encoding="utf-8")
        )
        mq = json.loads(
            (ROOT / "sources" / "simplexmq.lock").read_text(encoding="utf-8")
        )
        for manifest in (chat, mq):
            self.assertRegex(manifest["commit"], r"^[0-9a-f]{40}$")
            self.assertRegex(
                manifest.get("branch", ""), r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$"
            )
        self.assertEqual(chat["dependencies"]["simplexmq"]["commit"], mq["commit"])
        self.assertEqual(chat["branch"], "master")
        self.assertTrue(re.search(r"[0-9a-f]{40}", chat["notes"]))

    def test_workflows_are_manual_only(self):
        """workflow_dispatch must be the sole trigger for every workflow."""
        import yaml

        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            triggers = data.get("on", data.get(True))
            self.assertIsInstance(triggers, dict, path.name)
            self.assertEqual(set(triggers), {"workflow_dispatch"}, path.name)

    def test_ghc914_toolchain_is_pinned_consistently(self):
        dockerfile = (ROOT / "Dockerfile.simplex-cli").read_text(encoding="utf-8")
        self.assertIn("ARG GHC_VERSION=9.14.2", dockerfile)
        self.assertIn("ARG CABAL_VERSION=3.16.1.0", dockerfile)
        self.assertIn(
            f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", dockerfile
        )
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn(f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", ci)
        self.assertIn("install ghc 9.14.2 --set", ci)
        self.assertIn("install cabal 3.16.1.0 --set", ci)
        self.assertIn("ghc-9.14.2-cabal-3.16.1.0", ci)
        build = (ROOT / "scripts" / "ci" / "build-simplex-source.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('REQUIRED_GHC_VERSION="9.14.2"', build)
        self.assertIn('REQUIRED_CABAL_VERSION="3.16.1.0"', build)
        self.assertIn(f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", build)
        self.assertIn("ensure_toolchain", build)


if __name__ == "__main__":
    unittest.main()
