#!/usr/bin/env python3
"""Resolve and verify pinned SimpleX Chat and SimpleXMQ source revisions.

This module is used by the scheduled snapshot update workflow, local update
tooling and static tests. It resolves immutable 40-hex commits, checks that
simplex-chat's cabal.project pins the selected simplexmq commit, records
SHA-256 fingerprints of the upstream build metadata and writes candidate lock
manifests atomically. It never builds code, connects to SimpleX services or
modifies tracked files unless an explicit output/apply command is requested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CHAT_URL = "https://github.com/simplex-chat/simplex-chat.git"
MQ_URL = "https://github.com/simplex-chat/simplexmq.git"
CHAT_REPO_URL = "https://github.com/simplex-chat/simplex-chat"
MQ_REPO_URL = "https://github.com/simplex-chat/simplexmq"
RAW_BASE = "https://raw.githubusercontent.com"
CHAT_LOCK = Path("sources/simplex-chat.lock")
MQ_LOCK = Path("sources/simplexmq.lock")
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9A-Za-z]+)*$")
SNAPSHOT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
PATCH_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.patch$")

# Exact upstream build inputs whose hashes are recorded in the lock manifests.
CHAT_HASHED_FILES = ("cabal.project", "simplex-chat.cabal")
MQ_HASHED_FILES = ("cabal.project", "simplexmq.cabal")


class SourceError(RuntimeError):
    """Raised when upstream metadata or manifests are invalid/incompatible."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def validate_branch(branch: str) -> str:
    if (
        not BRANCH_RE.fullmatch(branch)
        or ".." in branch
        or "//" in branch
        or branch.startswith(("-", ".", "/"))
        or branch.endswith(("/", ".", ".lock"))
        or any(part in ("", ".", "..") for part in branch.split("/"))
    ):
        raise SourceError(f"invalid branch name: {branch!r}")
    return branch


def validate_commit(commit: str, label: str = "commit") -> str:
    value = commit.strip().lower()
    if not FULL_SHA_RE.fullmatch(value):
        raise SourceError(f"{label} must be a full 40-hex SHA: {commit!r}")
    return value


def parse_cabal_project_pin(text: str) -> str:
    """Return the unique 40-hex simplexmq tag pinned in cabal.project."""
    pins: list[str] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        if lines[index].strip() != "source-repository-package":
            index += 1
            continue
        block: list[str] = []
        index += 1
        while index < len(lines):
            line = lines[index]
            stripped = line.strip()
            if stripped and not line[0].isspace() and not stripped.startswith("--"):
                break
            block.append(line)
            index += 1
        fields: dict[str, str] = {}
        for raw_line in block:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            field = re.match(r"^([A-Za-z][A-Za-z0-9-]*)\s*:\s*(.*?)\s*$", stripped)
            if field:
                key = field.group(1).lower()
                if key in fields:
                    raise SourceError(
                        f"duplicate {key!r} field in source-repository-package stanza"
                    )
                fields[key] = field.group(2)
        location = fields.get("location", "")
        if "simplexmq" not in location:
            continue
        if location != MQ_URL:
            raise SourceError(
                f"unexpected simplexmq source-repository-package location: {location!r}"
            )
        if fields.get("type", "").lower() != "git":
            raise SourceError("simplexmq source-repository-package must use type: git")
        tag = fields.get("tag", "")
        if not FULL_SHA_RE.fullmatch(tag.lower()):
            raise SourceError(
                "simplexmq source-repository-package must declare exactly one "
                "full 40-hex tag"
            )
        if "branch" in fields or "subdir" in fields:
            raise SourceError(
                "simplexmq source-repository-package must not use branch/subdir"
            )
        pins.append(tag.lower())
    if not pins:
        raise SourceError(
            "simplexmq source-repository-package not found in cabal.project"
        )
    if len(set(pins)) != 1:
        raise SourceError(
            f"conflicting simplexmq pins in cabal.project: {sorted(set(pins))}"
        )
    return pins[0]


def parse_cabal_version(text: str) -> str:
    match = re.search(r"(?m)^version:\s*([^\s]+)\s*$", text)
    if not match:
        raise SourceError("version field not found in cabal file")
    return match.group(1)


def resolve_branch_commit(url: str, branch: str) -> str:
    validate_branch(branch)
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", "ls-remote", url, f"refs/heads/{branch}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError(f"could not resolve {url} branch {branch}: {exc}") from exc
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise SourceError(
            f"could not resolve unique refs/heads/{branch} in {url} "
            f"(found {len(lines)} matches)"
        )
    commit = lines[0].split()[0]
    return validate_commit(commit, f"{url} {branch} commit")


def download_bytes(url: str, *, attempts: int = 3, timeout: int = 60) -> bytes:
    if not url.startswith("https://"):
        raise SourceError(f"refusing non-HTTPS upstream URL: {url}")
    last_error: Exception | None = None
    context = ssl.create_default_context()
    request = urllib.request.Request(
        url, headers={"User-Agent": "crawlerbot-source-verifier"}
    )
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(
                request, timeout=timeout, context=context
            ) as resp:
                if resp.status != 200:
                    raise SourceError(f"HTTP {resp.status} fetching {url}")
                data = resp.read(2**20 + 1)
                if len(data) > 2**20:
                    raise SourceError(f"upstream metadata exceeds 1 MiB: {url}")
                return data
        except (OSError, urllib.error.URLError, SourceError) as exc:
            last_error = exc
            if attempt < attempts:
                time.sleep(attempt)
    raise SourceError(f"failed to fetch {url}: {last_error}")


def fetch_upstream_file(
    repo: str, commit: str, filename: str, *, fetch: Callable[[str], bytes]
) -> bytes:
    url = f"{RAW_BASE}/simplex-chat/{repo}/{commit}/{filename}"
    return fetch(url)


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"invalid JSON manifest {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SourceError(f"manifest {path} must be a JSON object")
    return data


def validate_upstream_hashes(
    manifest: dict[str, Any], required_files: tuple[str, ...], path: Path
) -> None:
    hashes = manifest.get("upstream_sha256")
    if not isinstance(hashes, dict):
        raise SourceError(f"{path}: upstream_sha256 mapping is required")
    if set(hashes) != set(required_files):
        raise SourceError(
            f"{path}: upstream_sha256 keys must be {sorted(required_files)}"
        )
    for name in required_files:
        value = hashes.get(name)
        if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
            raise SourceError(
                f"{path}: upstream_sha256[{name!r}] is not a SHA-256 hex digest"
            )


def validate_patch_list(manifest: dict[str, Any], path: Path) -> None:
    patches = manifest.get("patches")
    if not isinstance(patches, list):
        raise SourceError(f"{path}: patches must be a list (use [] for no patches)")
    seen: set[str] = set()
    for entry in patches:
        if not isinstance(entry, dict):
            raise SourceError(f"{path}: each patches entry must be an object")
        name = entry.get("file")
        digest = entry.get("sha256")
        if not isinstance(name, str) or not PATCH_FILE_RE.fullmatch(name):
            raise SourceError(f"{path}: invalid patch filename {name!r}")
        if name in seen:
            raise SourceError(f"{path}: duplicate patch entry {name}")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise SourceError(f"{path}: patch {name} has invalid sha256")
        seen.add(name)


def validate_locks(
    chat: dict[str, Any],
    mq: dict[str, Any],
    *,
    chat_path: Path = CHAT_LOCK,
    mq_path: Path = MQ_LOCK,
) -> None:
    for manifest, path, expected_name, expected_url in (
        (chat, chat_path, "simplex-chat", CHAT_REPO_URL),
        (mq, mq_path, "simplexmq", MQ_REPO_URL),
    ):
        if manifest.get("name") != expected_name:
            raise SourceError(f"{path}: unexpected name {manifest.get('name')!r}")
        if manifest.get("url") != expected_url:
            raise SourceError(f"{path}: unexpected repository URL")
        commit = manifest.get("commit")
        if not isinstance(commit, str) or not FULL_SHA_RE.fullmatch(commit):
            raise SourceError(f"{path}: commit must be a full 40-hex SHA")
        branch = manifest.get("branch")
        if not isinstance(branch, str):
            raise SourceError(f"{path}: branch is required")
        validate_branch(branch)
        version = manifest.get("version")
        if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
            raise SourceError(f"{path}: invalid version {version!r}")
        snapshot = manifest.get("snapshot_date")
        if not isinstance(snapshot, str) or not SNAPSHOT_RE.fullmatch(snapshot):
            raise SourceError(f"{path}: invalid snapshot_date {snapshot!r}")
        validate_patch_list(manifest, path)
    dependencies = chat.get("dependencies")
    if not isinstance(dependencies, dict):
        raise SourceError(f"{chat_path}: dependencies mapping is required")
    mq_dep = dependencies.get("simplexmq")
    if not isinstance(mq_dep, dict):
        raise SourceError(f"{chat_path}: dependencies.simplexmq mapping is required")
    if mq_dep.get("url") != MQ_REPO_URL:
        raise SourceError(f"{chat_path}: unexpected dependencies.simplexmq.url")
    dependency = mq_dep.get("commit")
    if dependency != mq.get("commit"):
        raise SourceError(
            "simplex-chat lock declares simplexmq "
            f"{dependency!r}, but simplexmq lock is {mq.get('commit')!r}"
        )
    validate_upstream_hashes(chat, CHAT_HASHED_FILES, chat_path)
    validate_upstream_hashes(mq, MQ_HASHED_FILES, mq_path)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def dump_lock(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


def atomic_write_pair(
    first_path: Path, first_text: str, second_path: Path, second_text: str
) -> None:
    """Atomically stage both lock files and restore the first if replace fails."""
    first_original = first_path.read_text(encoding="utf-8")
    second_original = second_path.read_text(encoding="utf-8")
    staged: list[tuple[str, Path]] = []
    try:
        for path, text in ((first_path, first_text), (second_path, second_text)):
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.fchmod(handle.fileno(), 0o644)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            staged.append((tmp_name, path))
        os.replace(staged[0][0], first_path)
        try:
            os.replace(staged[1][0], second_path)
        except Exception:
            atomic_write(first_path, first_original)
            atomic_write(second_path, second_original)
            raise
    finally:
        for tmp_name, _path in staged:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def updated_locks(
    chat: dict[str, Any],
    mq: dict[str, Any],
    *,
    chat_commit: str,
    mq_commit: str,
    chat_version: str,
    mq_version: str,
    chat_hashes: dict[str, str],
    mq_hashes: dict[str, str],
    chat_branch: str | None = None,
    mq_branch: str | None = None,
    snapshot_date: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    new_chat = json.loads(json.dumps(chat))
    new_mq = json.loads(json.dumps(mq))
    old_mq_commit = str(mq.get("commit", ""))
    now = snapshot_date or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_chat.update(
        {
            "commit": validate_commit(chat_commit, "simplex-chat commit"),
            "version": chat_version,
            "snapshot_date": now,
            "upstream_sha256": {name: chat_hashes[name] for name in CHAT_HASHED_FILES},
        }
    )
    if chat_branch is not None:
        new_chat["branch"] = validate_branch(chat_branch)
    new_chat.setdefault("patches", [])
    if old_mq_commit and isinstance(new_chat.get("notes"), str):
        new_chat["notes"] = new_chat["notes"].replace(old_mq_commit, mq_commit)
    new_chat.setdefault("dependencies", {}).setdefault("simplexmq", {})["commit"] = (
        validate_commit(mq_commit, "simplexmq commit")
    )
    new_chat["upstream_sha256"] = {
        name: chat_hashes[name] for name in CHAT_HASHED_FILES
    }
    new_mq.update(
        {
            "commit": validate_commit(mq_commit, "simplexmq commit"),
            "version": mq_version,
            "snapshot_date": now,
            "upstream_sha256": {name: mq_hashes[name] for name in MQ_HASHED_FILES},
        }
    )
    if mq_branch is not None:
        new_mq["branch"] = validate_branch(mq_branch)
    new_mq.setdefault("patches", [])
    if old_mq_commit and isinstance(new_mq.get("notes"), str):
        new_mq["notes"] = new_mq["notes"].replace(old_mq_commit, mq_commit)
    validate_locks(new_chat, new_mq)
    return new_chat, new_mq


def resolve_update(
    chat: dict[str, Any],
    mq: dict[str, Any],
    *,
    chat_branch: str | None = None,
    mq_branch: str | None = None,
    chat_commit: str | None = None,
    mq_commit: str | None = None,
    snapshot_date: str | None = None,
    fetch: Callable[[str], bytes] = download_bytes,
    resolve_ref: Callable[[str, str], str] = resolve_branch_commit,
    chat_url: str = CHAT_URL,
    mq_url: str = MQ_URL,
) -> dict[str, Any]:
    """Resolve the candidate upstream pair and return candidate manifests."""
    # Allow manifests that predate the integrity fields as input templates;
    # the candidate output always carries them.
    for manifest, path in ((chat, CHAT_LOCK), (mq, MQ_LOCK)):
        if not isinstance(manifest.get("commit"), str) or not FULL_SHA_RE.fullmatch(
            manifest["commit"]
        ):
            raise SourceError(f"{path}: existing commit is not a full 40-hex SHA")
    branch_chat = validate_branch(chat_branch or str(chat.get("branch", "master")))
    branch_mq = validate_branch(mq_branch or str(mq.get("branch", "master")))
    resolved_chat = (
        validate_commit(chat_commit, "simplex-chat commit")
        if chat_commit
        else validate_commit(resolve_ref(chat_url, branch_chat), "simplex-chat commit")
    )
    # Record the observed branch independently of the dependency selected by Chat.
    mq_head = validate_commit(resolve_ref(mq_url, branch_mq), "simplexmq branch head")
    chat_project = fetch_upstream_file(
        "simplex-chat", resolved_chat, "cabal.project", fetch=fetch
    )
    chat_project_text = chat_project.decode("utf-8")
    chat_pin = parse_cabal_project_pin(chat_project_text)
    if mq_commit:
        resolved_mq = validate_commit(mq_commit, "simplexmq commit")
        if resolved_mq != chat_pin:
            raise SourceError(
                f"incompatible snapshots: simplex-chat {resolved_chat} pins simplexmq "
                f"{chat_pin}, but {resolved_mq} was requested"
            )
    else:
        resolved_mq = chat_pin
    chat_cabal = fetch_upstream_file(
        "simplex-chat", resolved_chat, "simplex-chat.cabal", fetch=fetch
    )
    mq_project = fetch_upstream_file(
        "simplexmq", resolved_mq, "cabal.project", fetch=fetch
    )
    mq_cabal = fetch_upstream_file(
        "simplexmq", resolved_mq, "simplexmq.cabal", fetch=fetch
    )
    if not mq_project.strip():
        raise SourceError(f"simplexmq {resolved_mq} cabal.project is empty")
    chat_hashes = {
        "cabal.project": sha256_bytes(chat_project),
        "simplex-chat.cabal": sha256_bytes(chat_cabal),
    }
    mq_hashes = {
        "cabal.project": sha256_bytes(mq_project),
        "simplexmq.cabal": sha256_bytes(mq_cabal),
    }
    chat_version = parse_cabal_version(chat_cabal.decode("utf-8"))
    mq_version = parse_cabal_version(mq_cabal.decode("utf-8"))
    old_chat_commit = str(chat.get("commit"))
    old_mq_commit = str(mq.get("commit"))
    revision_changed = (
        resolved_chat != old_chat_commit
        or resolved_mq != old_mq_commit
        or chat.get("branch") != branch_chat
        or mq.get("branch") != branch_mq
        or chat.get("version") != chat_version
        or mq.get("version") != mq_version
    )
    old_chat_hashes = chat.get("upstream_sha256")
    old_mq_hashes = mq.get("upstream_sha256")
    for manifest, commit, hashes in (
        (chat, resolved_chat, chat_hashes),
        (mq, resolved_mq, mq_hashes),
    ):
        if manifest["commit"] == commit and "upstream_sha256" in manifest:
            for name, digest in hashes.items():
                if manifest["upstream_sha256"].get(name) != digest:
                    raise SourceError(
                        f"{manifest['name']} {commit}: {name} changed at an immutable revision"
                    )
    metadata_changed = (
        old_chat_hashes != chat_hashes
        or old_mq_hashes != mq_hashes
        or "patches" not in chat
        or "patches" not in mq
    )
    changed = revision_changed or metadata_changed
    if changed:
        new_chat, new_mq = updated_locks(
            chat,
            mq,
            chat_commit=resolved_chat,
            mq_commit=resolved_mq,
            chat_version=chat_version,
            mq_version=mq_version,
            chat_hashes=chat_hashes,
            mq_hashes=mq_hashes,
            chat_branch=branch_chat,
            mq_branch=branch_mq,
            snapshot_date=snapshot_date,
        )
        chat_text = dump_lock(new_chat)
        mq_text = dump_lock(new_mq)
    else:
        new_chat, new_mq = chat, mq
        chat_text = dump_lock(new_chat)
        mq_text = dump_lock(new_mq)
        if chat_text != dump_lock(chat) or mq_text != dump_lock(mq):
            raise SourceError("internal error serializing unchanged manifests")
        validate_locks(new_chat, new_mq)
    return {
        "changed": changed,
        "chat_commit": resolved_chat,
        "mq_commit": resolved_mq,
        "mq_head": mq_head,
        "chat_branch": branch_chat,
        "mq_branch": branch_mq,
        "chat_version": chat_version,
        "mq_version": mq_version,
        "chat_hashes": chat_hashes,
        "mq_hashes": mq_hashes,
        "previous_chat_commit": old_chat_commit,
        "previous_mq_commit": old_mq_commit,
        "chat_lock": new_chat,
        "mq_lock": new_mq,
        "chat_lock_text": chat_text,
        "mq_lock_text": mq_text,
    }


def write_github_outputs(path: Path, values: dict[str, str]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value:
                raise SourceError(f"GitHub output {key!r} must be a single line")
            handle.write(f"{key}={value}\n")


def summary_markdown(
    result: dict[str, Any], base_chat_sha: str, base_mq_sha: str
) -> str:
    changed = "yes" if result["changed"] else "no"
    lines = [
        "## SimpleX snapshot resolution",
        "",
        f"- Changed: **{changed}**",
        (
            f"- simplex-chat: `{result['previous_chat_commit']}` -> "
            f"`{result['chat_commit']}` (v{result['chat_version']}, "
            f"branch `{result['chat_branch']}`)"
        ),
        (
            f"- simplexmq: `{result['previous_mq_commit']}` -> "
            f"`{result['mq_commit']}` (v{result['mq_version']}, "
            f"branch `{result['mq_branch']}`)"
        ),
        "",
        f"- Observed simplexmq branch head: `{result['mq_head']}` (Chat pin takes precedence)",
        "",
        "### SHA-256 fingerprints",
        "",
        f"- base `sources/simplex-chat.lock`: `{base_chat_sha}`",
        f"- base `sources/simplexmq.lock`: `{base_mq_sha}`",
    ]
    for name, digest in result["chat_hashes"].items():
        lines.append(f"- simplex-chat `{name}`: `{digest}`")
    for name, digest in result["mq_hashes"].items():
        lines.append(f"- simplexmq `{name}`: `{digest}`")
    lines.append("")
    return "\n".join(lines)


def command_resolve(args: argparse.Namespace) -> int:
    chat_path = Path(args.chat_lock)
    mq_path = Path(args.mq_lock)
    chat = read_json(chat_path)
    mq = read_json(mq_path)
    validate_locks(chat, mq, chat_path=chat_path, mq_path=mq_path)
    result = resolve_update(
        chat,
        mq,
        chat_branch=args.chat_branch or None,
        mq_branch=args.mq_branch or None,
        chat_commit=args.chat_commit or None,
        mq_commit=args.mq_commit or None,
        snapshot_date=args.snapshot_date or None,
    )
    base_chat_sha = sha256_file(chat_path)
    base_mq_sha = sha256_file(mq_path)
    output_dir = Path(args.output_dir)
    if output_dir.resolve() == chat_path.resolve().parent:
        raise SourceError("candidate output directory must not overwrite source locks")
    output_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(output_dir / "simplex-chat.lock", result["chat_lock_text"])
    atomic_write(output_dir / "simplexmq.lock", result["mq_lock_text"])
    metadata = {
        "changed": result["changed"],
        "previous": {
            "chat_commit": result["previous_chat_commit"],
            "mq_commit": result["previous_mq_commit"],
            "chat_lock_sha256": base_chat_sha,
            "mq_lock_sha256": base_mq_sha,
        },
        "mq_head": result["mq_head"],
        "candidate": {
            "chat_commit": result["chat_commit"],
            "mq_commit": result["mq_commit"],
            "chat_version": result["chat_version"],
            "mq_version": result["mq_version"],
            "chat_branch": result["chat_branch"],
            "mq_branch": result["mq_branch"],
            "chat_sha256": result["chat_hashes"],
            "mq_sha256": result["mq_hashes"],
        },
        "candidate_lock_sha256": {
            "simplex-chat.lock": sha256_bytes(result["chat_lock_text"].encode("utf-8")),
            "simplexmq.lock": sha256_bytes(result["mq_lock_text"].encode("utf-8")),
        },
    }
    atomic_write(
        output_dir / "metadata.json",
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
    )
    outputs = {
        "changed": "true" if result["changed"] else "false",
        "chat_commit": result["chat_commit"],
        "mq_commit": result["mq_commit"],
        "previous_chat_commit": result["previous_chat_commit"],
        "previous_mq_commit": result["previous_mq_commit"],
        "base_chat_lock_sha256": base_chat_sha,
        "base_mq_lock_sha256": base_mq_sha,
        "candidate_chat_lock_sha256": metadata["candidate_lock_sha256"][
            "simplex-chat.lock"
        ],
        "candidate_mq_lock_sha256": metadata["candidate_lock_sha256"]["simplexmq.lock"],
    }
    if args.github_output:
        write_github_outputs(Path(args.github_output), outputs)
    summary = summary_markdown(result, base_chat_sha, base_mq_sha)
    if args.summary:
        with Path(args.summary).open("a", encoding="utf-8") as handle:
            handle.write(summary)
    print(summary, end="")
    return 0


def command_apply(args: argparse.Namespace) -> int:
    candidate_dir = Path(args.candidate_dir)
    chat_path = Path(args.chat_lock)
    mq_path = Path(args.mq_lock)
    candidate_chat_path = candidate_dir / "simplex-chat.lock"
    candidate_mq_path = candidate_dir / "simplexmq.lock"
    candidate_chat_text = candidate_chat_path.read_text(encoding="utf-8")
    candidate_mq_text = candidate_mq_path.read_text(encoding="utf-8")
    try:
        candidate_chat = json.loads(candidate_chat_text)
        candidate_mq = json.loads(candidate_mq_text)
    except json.JSONDecodeError as exc:
        raise SourceError(f"invalid candidate lock JSON: {exc}") from exc
    if not isinstance(candidate_chat, dict) or not isinstance(candidate_mq, dict):
        raise SourceError("candidate lock manifests must be JSON objects")
    validate_locks(
        candidate_chat,
        candidate_mq,
        chat_path=candidate_chat_path,
        mq_path=candidate_mq_path,
    )
    if (
        args.expected_chat_commit
        and candidate_chat["commit"] != args.expected_chat_commit
    ):
        raise SourceError(
            f"candidate simplex-chat commit {candidate_chat['commit']} does not match "
            f"expected {args.expected_chat_commit}"
        )
    if args.expected_mq_commit and candidate_mq["commit"] != args.expected_mq_commit:
        raise SourceError(
            f"candidate simplexmq commit {candidate_mq['commit']} does not match "
            f"expected {args.expected_mq_commit}"
        )
    if (
        args.base_chat_lock_sha256
        and sha256_file(chat_path) != args.base_chat_lock_sha256
    ):
        raise SourceError(
            "sources/simplex-chat.lock changed during validation; refusing to overwrite"
        )
    if args.base_mq_lock_sha256 and sha256_file(mq_path) != args.base_mq_lock_sha256:
        raise SourceError(
            "sources/simplexmq.lock changed during validation; refusing to overwrite"
        )
    atomic_write_pair(
        chat_path,
        candidate_chat_text,
        mq_path,
        candidate_mq_text,
    )
    print(
        f"Applied candidate manifests: simplex-chat {candidate_chat['commit']} "
        f"(v{candidate_chat.get('version')}), simplexmq {candidate_mq['commit']} "
        f"(v{candidate_mq.get('version')})"
    )
    return 0


def command_validate(args: argparse.Namespace) -> int:
    chat_path = Path(args.chat_lock)
    mq_path = Path(args.mq_lock)
    chat = read_json(chat_path)
    mq = read_json(mq_path)
    validate_locks(chat, mq, chat_path=chat_path, mq_path=mq_path)
    print(
        f"manifest integrity OK: simplex-chat {chat['commit']} (v{chat['version']}), "
        f"simplexmq {mq['commit']} (v{mq['version']})"
    )
    return 0


def command_pin(args: argparse.Namespace) -> int:
    text = Path(args.cabal_project).read_text(encoding="utf-8")
    print(parse_cabal_project_pin(text))
    return 0


def command_verify_candidate(args: argparse.Namespace) -> int:
    chat_path = Path(args.chat_lock)
    mq_path = Path(args.mq_lock)
    chat = read_json(chat_path)
    mq = read_json(mq_path)
    validate_locks(chat, mq, chat_path=chat_path, mq_path=mq_path)
    for path, digest in (
        (chat_path, args.expected_chat_sha256),
        (mq_path, args.expected_mq_sha256),
    ):
        if sha256_file(path) != digest:
            raise SourceError(f"{path}: candidate lock SHA-256 mismatch")
    expected_chat = args.expected_chat_commit.strip().lower()
    expected_mq = args.expected_mq_commit.strip().lower()
    if chat["commit"] != validate_commit(expected_chat, "expected simplex-chat commit"):
        raise SourceError("downloaded simplex-chat manifest does not match input")
    if mq["commit"] != validate_commit(expected_mq, "expected simplexmq commit"):
        raise SourceError("downloaded simplexmq manifest does not match input")
    print(f"candidate manifests verified: {chat['commit']} + {mq['commit']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    resolve = sub.add_parser(
        "resolve", help="resolve candidate revisions and write lock files"
    )
    resolve.add_argument("--chat-lock", default=str(CHAT_LOCK))
    resolve.add_argument("--mq-lock", default=str(MQ_LOCK))
    resolve.add_argument("--chat-branch", default="")
    resolve.add_argument("--mq-branch", default="")
    resolve.add_argument("--chat-commit", default="")
    resolve.add_argument("--mq-commit", default="")
    resolve.add_argument("--snapshot-date", default="")
    resolve.add_argument("--output-dir", required=True)
    resolve.add_argument("--github-output", default="")
    resolve.add_argument("--summary", default="")
    resolve.set_defaults(func=command_resolve)

    apply_cmd = sub.add_parser("apply", help="atomically apply candidate lock files")
    apply_cmd.add_argument("--candidate-dir", required=True)
    apply_cmd.add_argument("--chat-lock", default=str(CHAT_LOCK))
    apply_cmd.add_argument("--mq-lock", default=str(MQ_LOCK))
    apply_cmd.add_argument("--expected-chat-commit", default="")
    apply_cmd.add_argument("--expected-mq-commit", default="")
    apply_cmd.add_argument("--base-chat-lock-sha256", default="")
    apply_cmd.add_argument("--base-mq-lock-sha256", default="")
    apply_cmd.set_defaults(func=command_apply)

    validate_cmd = sub.add_parser("validate", help="validate lock manifest integrity")
    validate_cmd.add_argument("--chat-lock", default=str(CHAT_LOCK))
    validate_cmd.add_argument("--mq-lock", default=str(MQ_LOCK))
    validate_cmd.set_defaults(func=command_validate)

    pin_cmd = sub.add_parser("pin", help="print simplexmq pin from cabal.project")
    pin_cmd.add_argument("cabal_project")
    pin_cmd.set_defaults(func=command_pin)

    verify_candidate = sub.add_parser(
        "verify-candidate", help="verify candidate manifests match expected commits"
    )
    verify_candidate.add_argument("--chat-lock", default=str(CHAT_LOCK))
    verify_candidate.add_argument("--mq-lock", default=str(MQ_LOCK))
    verify_candidate.add_argument("--expected-chat-commit", required=True)
    verify_candidate.add_argument("--expected-chat-sha256", required=True)
    verify_candidate.add_argument("--expected-mq-commit", required=True)
    verify_candidate.add_argument("--expected-mq-sha256", required=True)
    verify_candidate.set_defaults(func=command_verify_candidate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (SourceError, OSError, UnicodeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
