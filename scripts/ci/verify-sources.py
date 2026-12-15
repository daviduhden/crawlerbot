#!/usr/bin/env python3
"""Verify that a pinned simplex-chat cabal.project uses the expected simplexmq commit.

Checks the simplexmq source-repository-package stanza's 40-hex tag in the
cabal.project against the expected commit argument, and also rejects a
mismatching simplexmq commit declared in the chat lock JSON manifest (a
missing manifest entry is tolerated; the cabal pin is authoritative).
Exit codes: 2 usage error, 1 missing/mismatched pin, 0 compatible.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 4:
        print(
            "usage: verify-sources.py <chat.lock> <cabal.project> <expected-simplexmq-commit>",
            file=sys.stderr,
        )
        return 2
    lock_path, cabal_path, expected_mq = sys.argv[1], sys.argv[2], sys.argv[3]
    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    text = Path(cabal_path).read_text(encoding="utf-8")
    pinned = ""
    # Inspect source-repository-package stanzas and use the first one that
    # references simplexmq.git and has a full-length 40-hex tag line.
    for block in re.split(r"(?im)^source-repository-package\s*$", text)[1:]:
        block_text = block.split("source-repository-package", 1)[0]
        if "simplexmq.git" not in block_text:
            continue
        tag_m = re.search(r"(?im)^\s*tag:\s*([0-9a-f]{40})\s*$", block_text)
        if tag_m:
            pinned = tag_m.group(1).lower()
            break
    if not pinned:
        print(
            "simplexmq source-repository-package not found in cabal.project",
            file=sys.stderr,
        )
        return 1
    expected = expected_mq.lower()
    declared = str(
        lock.get("dependencies", {}).get("simplexmq", {}).get("commit", "")
    ).lower()
    # Reject both a cabal/expected mismatch and a contradicting manifest entry.
    if pinned != expected or (declared and declared != expected):
        print(
            f"incompatible snapshots: cabal.project pins simplexmq {pinned}, "
            f"expected {expected}, manifest declares {declared or '(none)'}",
            file=sys.stderr,
        )
        return 1
    print(f"compatible: simplex-chat {lock.get('commit')} requires simplexmq {pinned}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
