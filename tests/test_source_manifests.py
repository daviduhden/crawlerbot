"""Static assertions for pinned SimpleX source manifests, scripts and workflows."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import simplex_sources

GHCUP_METADATA_COMMIT = "a87e777ade5764a1edffa5626b1a60b9ea63edef"
GHCUP_SHA256_AMD64 = "9ed5da5449b48043a0d17e767c05d2ef585e25a639bb934329496c6d2fad9cf8"
GHCUP_SHA256_ARM64 = "65a5f05120288ee4f1a81d28825374b6af317456a351a586adfce90c6dc29e3b"


class SourceManifestTests(unittest.TestCase):
    def test_lock_manifests_are_immutable_and_compatible(self):
        chat_path = ROOT / "sources" / "simplex-chat.lock"
        mq_path = ROOT / "sources" / "simplexmq.lock"
        chat = json.loads(chat_path.read_text(encoding="utf-8"))
        mq = json.loads(mq_path.read_text(encoding="utf-8"))
        simplex_sources.validate_locks(chat, mq, chat_path=chat_path, mq_path=mq_path)
        self.assertEqual(chat["url"], "https://github.com/simplex-chat/simplex-chat")
        self.assertEqual(mq["url"], "https://github.com/simplex-chat/simplexmq")
        self.assertEqual(chat["branch"], "master")
        self.assertEqual(mq["branch"], "master")
        for manifest in (chat, mq):
            self.assertTrue(manifest.get("version"))
            self.assertRegex(
                manifest.get("snapshot_date", ""),
                r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
            )
            self.assertIn(mq["commit"], manifest.get("notes", ""))
        # No source patches are currently required; only policy READMEs exist.
        self.assertEqual(chat.get("patches"), [])
        self.assertEqual(mq.get("patches"), [])
        self.assertEqual(list((ROOT / "patches").glob("**/*.patch")), [])
        for name in ("simplex-chat", "simplexmq"):
            self.assertTrue((ROOT / "patches" / name / "README.md").is_file())

    def test_prepare_source_script_is_strict(self):
        script = (ROOT / "scripts" / "ci" / "prepare-simplex-source.sh").read_text(
            encoding="utf-8"
        )
        for needle in (
            "apply --check --whitespace=error",
            "apply --index --whitespace=error",
            "*.rej",
            "*.orig",
            "check_clean_tree",
            "rev-parse HEAD",
            "sha256sum",
            "prepare-simplex-source",
            "patch_series_sha256",
        ):
            self.assertIn(needle, script)
        for forbidden in ("--fuzz", " || true"):
            self.assertNotIn(forbidden, script)

    def test_workflows_have_scoped_triggers_and_permissions(self):
        expected = {
            "ci.yml": {"workflow_dispatch", "workflow_call"},
            "update-simplex.yml": {"workflow_dispatch", "schedule"},
        }
        workflows = {}
        for path in sorted((ROOT / ".github" / "workflows").glob("*.y*ml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            triggers = data.get("on", data.get(True))
            self.assertIsInstance(triggers, dict, path.name)
            self.assertEqual(
                set(triggers),
                expected.get(path.name, {"workflow_dispatch"}),
                path.name,
            )
            workflows[path.name] = data
        update = workflows["update-simplex.yml"]
        schedule = update.get("on", update.get(True))["schedule"]
        self.assertIsInstance(schedule, list)
        self.assertEqual(len(schedule), 1)
        self.assertEqual(len(str(schedule[0]["cron"]).split()), 5)
        self.assertFalse(update["concurrency"]["cancel-in-progress"])
        jobs = update["jobs"]
        self.assertIn("publish", jobs)
        self.assertEqual(jobs["publish"]["permissions"], {"contents": "write"})
        for job_id, job in jobs.items():
            if job_id != "publish":
                self.assertNotEqual(
                    (job.get("permissions") or {}).get("contents"), "write", job_id
                )
        self.assertIn("validate", jobs)
        self.assertEqual(jobs["validate"]["uses"], "./.github/workflows/ci.yml")
        self.assertIn("resolve", jobs["publish"]["needs"])
        self.assertIn("prepare-sources", jobs["publish"]["needs"])
        self.assertIn("validate", jobs["publish"]["needs"])
        ci_jobs = workflows["ci.yml"]["jobs"]
        for job in ci_jobs.values():
            steps = job.get("steps") or []
            self.assertTrue(
                any(
                    "Download candidate SimpleX manifests" in str(s.get("name", ""))
                    for s in steps
                ),
                job,
            )

    def test_ghc914_toolchain_is_pinned_consistently(self):
        dockerfile = (ROOT / "Dockerfile.simplex-cli").read_text(encoding="utf-8")
        self.assertIn("ARG GHC_VERSION=9.14.2", dockerfile)
        self.assertIn("ARG CABAL_VERSION=3.16.1.0", dockerfile)
        self.assertIn("ARG GHCUP_VERSION=0.2.6.2", dockerfile)
        self.assertIn(
            f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", dockerfile
        )
        self.assertIn(GHCUP_SHA256_AMD64, dockerfile)
        self.assertIn(GHCUP_SHA256_ARM64, dockerfile)
        for needle in (
            "prepare-simplex-source.sh",
            "verify-sources.py",
            "simplex_sources.py",
            "COPY patches ./patches",
            "simplex-chat.source.json",
        ):
            self.assertIn(needle, dockerfile)
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn(f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", ci)
        self.assertIn("install ghc 9.14.2 --set", ci)
        self.assertIn("install cabal 3.16.1.0 --set", ci)
        self.assertIn("ghc-9.14.2-cabal-3.16.1.0", ci)
        self.assertIn("scripts/ci/prepare-simplex-source.sh", ci)
        self.assertIn("scripts/ci/verify-sources.py", ci)
        self.assertIn("scripts/ci/simplex_sources.py", ci)
        self.assertIn("sha256sum -c SHA256SUMS", ci)
        self.assertIn("if-no-files-found: error", ci)
        build = (ROOT / "scripts" / "ci" / "build-simplex-source.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn('REQUIRED_GHC_VERSION="9.14.2"', build)
        self.assertIn('REQUIRED_CABAL_VERSION="3.16.1.0"', build)
        self.assertIn(f"ghcup-metadata/{GHCUP_METADATA_COMMIT}/ghcup-0.1.0.yaml", build)
        self.assertIn(GHCUP_SHA256_AMD64, build)
        self.assertIn(GHCUP_SHA256_ARM64, build)
        self.assertIn("ensure_toolchain", build)
        self.assertIn("prepare-simplex-source.sh", build)
        self.assertIn("SHA256SUMS", build)


if __name__ == "__main__":
    unittest.main()
