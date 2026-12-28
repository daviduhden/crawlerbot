"""Unit tests for candidate resolution, manifest validation and verification."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import simplex_sources as ss

_VERIFY_SPEC = importlib.util.spec_from_file_location(
    "verify_sources", ROOT / "scripts" / "ci" / "verify-sources.py"
)
assert _VERIFY_SPEC is not None and _VERIFY_SPEC.loader is not None
verify_sources = importlib.util.module_from_spec(_VERIFY_SPEC)
_VERIFY_SPEC.loader.exec_module(verify_sources)


OLD_CHAT = "1" * 40
OLD_MQ = "2" * 40
NEW_CHAT = "3" * 40
NEW_MQ = "4" * 40
MQ_MASTER = "5" * 40


def sample_locks(
    chat_commit: str = OLD_CHAT,
    mq_commit: str = OLD_MQ,
    *,
    with_hashes: bool = True,
) -> tuple[dict, dict]:
    chat = {
        "name": "simplex-chat",
        "url": "https://github.com/simplex-chat/simplex-chat",
        "branch": "master",
        "commit": chat_commit,
        "version": "7.2.0.0",
        "snapshot_date": "2026-12-19T17:15:35Z",
        "dependencies": {
            "simplexmq": {
                "url": "https://github.com/simplex-chat/simplexmq",
                "commit": mq_commit,
            }
        },
        "notes": f"pins {mq_commit}",
        "patches": [],
    }
    mq = {
        "name": "simplexmq",
        "url": "https://github.com/simplex-chat/simplexmq",
        "branch": "master",
        "commit": mq_commit,
        "version": "7.2.0.0",
        "snapshot_date": "2026-12-19T17:15:35Z",
        "notes": f"commit {mq_commit}",
        "patches": [],
    }
    if with_hashes:
        chat["upstream_sha256"] = {
            "cabal.project": "a" * 64,
            "simplex-chat.cabal": "b" * 64,
        }
        mq["upstream_sha256"] = {
            "cabal.project": "c" * 64,
            "simplexmq.cabal": "d" * 64,
        }
    return chat, mq


CABAL_PROJECT = f"""
packages: .
source-repository-package
    type: git
    location: https://github.com/simplex-chat/simplexmq.git
    tag: {NEW_MQ}
"""
CHAT_CABAL = "name: simplex-chat\nversion: 7.2.0.1\n"
MQ_PROJECT = "packages: .\nindex-state: 2026-11-28T00:00:00Z\n"
MQ_CABAL = "name: simplexmq\nversion: 7.2.0.2\n"
MQ_CABAL_OLD = "name: simplexmq\nversion: 7.2.0.0\n"


class CabalParsingTests(unittest.TestCase):
    def test_parse_pin_and_version(self):
        self.assertEqual(ss.parse_cabal_project_pin(CABAL_PROJECT), NEW_MQ)
        self.assertEqual(ss.parse_cabal_version(CHAT_CABAL), "7.2.0.1")
        with self.assertRaises(ss.SourceError):
            ss.parse_cabal_project_pin("packages: .\n")
        with self.assertRaises(ss.SourceError):
            ss.parse_cabal_project_pin(
                "source-repository-package\n location: x/simplexmq.git\n tag: "
                + "a" * 40
                + "\nsource-repository-package\n location: y/simplexmq.git\n tag: "
                + "b" * 40
                + "\n"
            )
        with self.assertRaises(ss.SourceError):
            ss.parse_cabal_version("name: x\n")

    def test_branch_and_commit_validation(self):
        self.assertEqual(ss.validate_branch("master"), "master")
        for bad in ("", "../evil", "master/", "bad name", "x.lock"):
            with self.assertRaises(ss.SourceError, msg=bad):
                ss.validate_branch(bad)
        self.assertEqual(ss.validate_commit("A" * 40), "a" * 40)
        with self.assertRaises(ss.SourceError):
            ss.validate_commit("abc")


class ResolveUpdateTests(unittest.TestCase):
    def test_resolves_chat_pin_not_mq_master(self):
        chat, mq = sample_locks(with_hashes=False)
        files = {
            f"simplex-chat/{NEW_CHAT}/cabal.project": CABAL_PROJECT.encode(),
            f"simplex-chat/{NEW_CHAT}/simplex-chat.cabal": CHAT_CABAL.encode(),
            f"simplexmq/{NEW_MQ}/cabal.project": MQ_PROJECT.encode(),
            f"simplexmq/{NEW_MQ}/simplexmq.cabal": MQ_CABAL.encode(),
        }

        def fetch(url: str) -> bytes:
            key = url.replace("https://raw.githubusercontent.com/simplex-chat/", "")
            if key in files:
                return files[key]
            raise AssertionError(url)

        result = ss.resolve_update(
            chat,
            mq,
            chat_commit=NEW_CHAT,
            snapshot_date="2026-12-27T00:00:00Z",
            fetch=fetch,
            resolve_ref=lambda url, branch: MQ_MASTER,
        )
        self.assertTrue(result["changed"])
        self.assertEqual(result["chat_commit"], NEW_CHAT)
        self.assertEqual(result["mq_commit"], NEW_MQ)
        self.assertNotEqual(result["mq_commit"], MQ_MASTER)
        self.assertEqual(result["mq_head"], MQ_MASTER)
        new_chat = result["chat_lock"]
        new_mq = result["mq_lock"]
        self.assertEqual(new_chat["commit"], NEW_CHAT)
        self.assertEqual(new_chat["version"], "7.2.0.1")
        self.assertEqual(new_chat["dependencies"]["simplexmq"]["commit"], NEW_MQ)
        self.assertEqual(new_chat["snapshot_date"], "2026-12-27T00:00:00Z")
        self.assertEqual(new_mq["version"], "7.2.0.2")
        self.assertEqual(
            new_chat["upstream_sha256"]["cabal.project"],
            ss.sha256_bytes(CABAL_PROJECT.encode()),
        )
        self.assertIn(NEW_MQ, new_chat["notes"])
        ss.validate_locks(new_chat, new_mq)

    def test_explicit_mq_mismatch_is_rejected(self):
        chat, mq = sample_locks(with_hashes=False)
        with self.assertRaises(ss.SourceError):
            ss.resolve_update(
                chat,
                mq,
                chat_commit=NEW_CHAT,
                mq_commit=MQ_MASTER,
                fetch=lambda url: CABAL_PROJECT.encode(),
                resolve_ref=lambda url, branch: NEW_CHAT,
            )

    def test_unchanged_pair_is_noop(self):
        chat, mq = sample_locks()
        files = {
            f"simplex-chat/{OLD_CHAT}/cabal.project": f"""
source-repository-package
    type: git
    location: https://github.com/simplex-chat/simplexmq.git
    tag: {OLD_MQ}
""".encode(),
            f"simplex-chat/{OLD_CHAT}/simplex-chat.cabal": (
                b"name: simplex-chat\nversion: 7.2.0.0\n"
            ),
            f"simplexmq/{OLD_MQ}/cabal.project": MQ_PROJECT.encode(),
            f"simplexmq/{OLD_MQ}/simplexmq.cabal": MQ_CABAL_OLD.encode(),
        }
        chat["upstream_sha256"] = {
            "cabal.project": ss.sha256_bytes(
                files[f"simplex-chat/{OLD_CHAT}/cabal.project"]
            ),
            "simplex-chat.cabal": ss.sha256_bytes(
                files[f"simplex-chat/{OLD_CHAT}/simplex-chat.cabal"]
            ),
        }
        mq["upstream_sha256"] = {
            "cabal.project": ss.sha256_bytes(
                files[f"simplexmq/{OLD_MQ}/cabal.project"]
            ),
            "simplexmq.cabal": ss.sha256_bytes(
                files[f"simplexmq/{OLD_MQ}/simplexmq.cabal"]
            ),
        }

        def fetch(url: str) -> bytes:
            return files[
                url.replace("https://raw.githubusercontent.com/simplex-chat/", "")
            ]

        result = ss.resolve_update(
            chat,
            mq,
            fetch=fetch,
            resolve_ref=lambda url, branch: (
                OLD_CHAT if url.endswith("/simplex-chat.git") else OLD_MQ
            ),
        )
        self.assertFalse(result["changed"])
        self.assertEqual(result["chat_lock_text"], ss.dump_lock(chat))
        self.assertEqual(result["mq_lock_text"], ss.dump_lock(mq))

        files[f"simplexmq/{OLD_MQ}/cabal.project"] += b"-- drift"
        with self.assertRaisesRegex(ss.SourceError, "immutable revision"):
            ss.resolve_update(
                chat,
                mq,
                chat_commit=OLD_CHAT,
                fetch=fetch,
                resolve_ref=lambda url, branch: MQ_MASTER,
            )

    def test_candidate_digest_covers_metadata_even_when_commits_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["verify-candidate"]
            for name, lock in zip(("chat", "mq"), sample_locks(), strict=True):
                path = Path(tmp) / f"{name}.lock"
                path.write_text(ss.dump_lock(lock), encoding="utf-8")
                args.extend(
                    [
                        f"--{name}-lock",
                        str(path),
                        f"--expected-{name}-commit",
                        lock["commit"],
                        f"--expected-{name}-sha256",
                        ss.sha256_file(path),
                    ]
                )
            self.assertEqual(ss.main(args), 0)
            with (Path(tmp) / "chat.lock").open("a", encoding="utf-8") as handle:
                handle.write(" ")
            self.assertEqual(ss.main(args), 1)

    def test_lock_validation_rejects_missing_or_bad_hashes(self):
        chat, mq = sample_locks(with_hashes=False)
        with self.assertRaises(ss.SourceError):
            ss.validate_locks(chat, mq)
        chat, mq = sample_locks()
        mq["upstream_sha256"]["simplexmq.cabal"] = "not-a-sha"
        with self.assertRaises(ss.SourceError):
            ss.validate_locks(chat, mq)


class ApplyAndVerifyTests(unittest.TestCase):
    def test_apply_refuses_base_drift_and_applies_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chat_path = root / "simplex-chat.lock"
            mq_path = root / "simplexmq.lock"
            base_chat, base_mq = sample_locks()
            chat_path.write_text(ss.dump_lock(base_chat), encoding="utf-8")
            mq_path.write_text(ss.dump_lock(base_mq), encoding="utf-8")
            candidate_dir = root / "candidate"
            candidate_dir.mkdir()
            new_chat, new_mq = sample_locks(chat_commit=NEW_CHAT, mq_commit=NEW_MQ)
            (candidate_dir / "simplex-chat.lock").write_text(
                ss.dump_lock(new_chat), encoding="utf-8"
            )
            (candidate_dir / "simplexmq.lock").write_text(
                ss.dump_lock(new_mq), encoding="utf-8"
            )
            args = [
                "apply",
                "--candidate-dir",
                str(candidate_dir),
                "--chat-lock",
                str(chat_path),
                "--mq-lock",
                str(mq_path),
                "--base-chat-lock-sha256",
                "0" * 64,
            ]
            self.assertEqual(ss.main(args), 1)
            self.assertEqual(json.loads(chat_path.read_text()), base_chat)
            args = [
                "apply",
                "--candidate-dir",
                str(candidate_dir),
                "--chat-lock",
                str(chat_path),
                "--mq-lock",
                str(mq_path),
                "--expected-chat-commit",
                NEW_CHAT,
                "--base-chat-lock-sha256",
                ss.sha256_file(chat_path),
                "--base-mq-lock-sha256",
                ss.sha256_file(mq_path),
            ]
            self.assertEqual(ss.main(args), 0)
            self.assertEqual(json.loads(chat_path.read_text())["commit"], NEW_CHAT)
            self.assertEqual(json.loads(mq_path.read_text())["commit"], NEW_MQ)

    def test_verify_sources_checks_pin_and_digests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chat, mq = sample_locks()
            cabal = root / "cabal.project"
            cabal.write_text(
                f"source-repository-package\n type: git\n location: "
                f"https://github.com/simplex-chat/simplexmq.git\n tag: {OLD_MQ}\n",
                encoding="utf-8",
            )
            chat_cabal = root / "simplex-chat.cabal"
            chat_cabal.write_text(
                "name: simplex-chat\nversion: 7.2.0.0\n", encoding="utf-8"
            )
            mq_project = root / "mq.project"
            mq_project.write_text("packages: .\n", encoding="utf-8")
            mq_cabal = root / "simplexmq.cabal"
            mq_cabal.write_text("name: simplexmq\nversion: 7.2.0.0\n", encoding="utf-8")
            chat["upstream_sha256"] = {
                "cabal.project": ss.sha256_file(cabal),
                "simplex-chat.cabal": ss.sha256_file(chat_cabal),
            }
            mq["upstream_sha256"] = {
                "cabal.project": ss.sha256_file(mq_project),
                "simplexmq.cabal": ss.sha256_file(mq_cabal),
            }
            chat_path = root / "simplex-chat.lock"
            mq_path = root / "simplexmq.lock"
            chat_path.write_text(ss.dump_lock(chat), encoding="utf-8")
            mq_path.write_text(ss.dump_lock(mq), encoding="utf-8")
            full_args = [
                str(chat_path),
                str(cabal),
                OLD_MQ,
                "--mq-lock",
                str(mq_path),
                "--chat-cabal",
                str(chat_cabal),
                "--mq-project",
                str(mq_project),
                "--mq-cabal",
                str(mq_cabal),
            ]
            self.assertEqual(verify_sources.main(full_args), 0)
            self.assertEqual(
                verify_sources.main([str(chat_path), str(cabal), NEW_MQ]), 1
            )
            self.assertEqual(
                verify_sources.main(
                    [str(chat_path), str(cabal), OLD_MQ, "--mq-lock", str(mq_path)]
                ),
                1,
            )
            cabal.write_text("source-repository-package\n", encoding="utf-8")
            self.assertEqual(verify_sources.main(full_args), 1)


if __name__ == "__main__":
    unittest.main()
