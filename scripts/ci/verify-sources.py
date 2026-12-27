#!/usr/bin/env python3
"""Verify pinned SimpleX Chat/SimpleXMQ compatibility and source integrity.

Checks that the simplexmq source-repository-package stanza in a pinned
simplex-chat cabal.project pins exactly the expected simplexmq commit, that the
lock manifests agree with each other, and (when source paths are supplied) that
the SHA-256 digests of upstream build metadata match the lock manifests.
Exit codes: 2 usage error, 1 missing/mismatched/invalid pin or digest, 0 OK.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from simplex_sources import (
    CHAT_HASHED_FILES,
    SourceError,
    parse_cabal_project_pin,
    read_json,
    sha256_file,
    validate_commit,
    validate_locks,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chat_lock", type=Path)
    parser.add_argument("cabal_project", type=Path)
    parser.add_argument("expected_simplexmq_commit")
    parser.add_argument("--mq-lock", type=Path, default=None)
    parser.add_argument("--chat-cabal", type=Path, default=None)
    parser.add_argument("--mq-project", type=Path, default=None)
    parser.add_argument("--mq-cabal", type=Path, default=None)
    return parser


def verify_digest(manifest: dict, name: str, path: Path, label: str) -> None:
    expected = manifest.get("upstream_sha256", {}).get(name)
    if not isinstance(expected, str):
        raise SourceError(f"{label}: missing upstream_sha256 entry for {name}")
    actual = sha256_file(path)
    if actual != expected:
        raise SourceError(
            f"{label}: {name} SHA-256 mismatch (expected {expected}, got {actual})"
        )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        optional_flags = {
            "--mq-lock": args.mq_lock,
            "--chat-cabal": args.chat_cabal,
            "--mq-project": args.mq_project,
            "--mq-cabal": args.mq_cabal,
        }
        supplied = {name for name, value in optional_flags.items() if value is not None}
        if supplied and len(supplied) != len(optional_flags):
            raise SourceError(
                "full integrity verification requires --mq-lock, --chat-cabal, "
                "--mq-project and --mq-cabal together"
            )
        full_integrity = bool(supplied)
        chat = read_json(args.chat_lock)
        expected = validate_commit(
            args.expected_simplexmq_commit, "expected simplexmq commit"
        )
        declared = (
            (chat.get("dependencies") or {}).get("simplexmq", {}).get("commit", "")
        )
        if declared != expected:
            raise SourceError(
                "simplex-chat lock declares simplexmq "
                f"{declared or '(missing)'}, expected {expected}"
            )
        pinned = parse_cabal_project_pin(args.cabal_project.read_text(encoding="utf-8"))
        if pinned != expected:
            raise SourceError(
                f"incompatible snapshots: cabal.project pins simplexmq {pinned}, "
                f"expected {expected}"
            )
        mq = read_json(args.mq_lock) if args.mq_lock else None
        if mq is not None:
            validate_locks(
                chat,
                mq,
                chat_path=args.chat_lock,
                mq_path=args.mq_lock,
            )
        else:
            hashes = chat.get("upstream_sha256")
            if not isinstance(hashes, dict) or set(hashes) != set(CHAT_HASHED_FILES):
                raise SourceError(
                    f"{args.chat_lock}: upstream_sha256 must contain {sorted(CHAT_HASHED_FILES)}"
                )
        verify_digest(chat, "cabal.project", args.cabal_project, str(args.chat_lock))
        if full_integrity:
            assert mq is not None
            assert args.chat_cabal is not None
            assert args.mq_project is not None
            assert args.mq_cabal is not None
            verify_digest(
                chat, "simplex-chat.cabal", args.chat_cabal, str(args.chat_lock)
            )
            verify_digest(mq, "cabal.project", args.mq_project, str(args.mq_lock))
            verify_digest(mq, "simplexmq.cabal", args.mq_cabal, str(args.mq_lock))
        print(
            f"compatible: simplex-chat {chat.get('commit')} (v{chat.get('version')}) "
            f"requires simplexmq {pinned}"
        )
        if mq is not None:
            print(
                f"lock integrity: simplexmq {mq.get('commit')} (v{mq.get('version')})"
            )
        return 0
    except (OSError, SourceError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
