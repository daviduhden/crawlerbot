#!/usr/bin/env python3
"""Static assertions for crawlerbot's versioned GitHub security configuration.

Validates configuration without contacting GitHub or executing workflows:
workflows remain workflow_dispatch-only except the reviewed scheduled
update-simplex workflow and reusable ci workflow, use least-privilege
permissions (write only on SARIF upload or the update publish job), pin
external actions to full commit SHAs with version comments, disable checkout
credential persistence, and declare timeouts/concurrency; Dependabot covers
the repository ecosystems; security policy/issue links use private
vulnerability reporting; and ignore files exclude local environment/key
material.
Exit 0 when all checks pass, 1 with errors on stderr otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
# Format check only: for annotated action tags, verify the pin is the peeled
# commit object SHA (refs/tags/<tag>^{}), not the annotated tag object SHA.
ACTION_REF_RE = re.compile(r"^[^@\s]+@([0-9a-f]{40})$")
USES_LINE_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(.*)$")
VERSION_COMMENT_RE = re.compile(r"#\s*v?\d")


def load_yaml(path: Path, errors: list[str]) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        errors.append(f"{path.relative_to(ROOT)}: cannot parse YAML: {exc}")
        return None


def iter_steps(jobs: dict[str, Any]):
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if isinstance(step, dict):
                yield job_id, step


ALLOWED_TRIGGERS = {
    "ci.yml": {"workflow_dispatch", "workflow_call"},
    "update-simplex.yml": {"workflow_dispatch", "schedule"},
}
DEFAULT_TRIGGERS = {"workflow_dispatch"}


def check_permissions(
    path: Path,
    job_id: str,
    permissions: Any,
    has_upload_sarif: bool,
    errors: list[str],
    *,
    allow_publish_write: bool = False,
) -> None:
    rel = path.relative_to(ROOT)
    if not isinstance(permissions, dict) or not permissions:
        errors.append(f"{rel}: {job_id}: permissions must be an explicit mapping")
        return
    for scope, level in permissions.items():
        if scope == "contents" and level == "read":
            continue
        if (
            scope == "contents"
            and level == "write"
            and allow_publish_write
            and rel.as_posix() == ".github/workflows/update-simplex.yml"
            and job_id == "publish"
        ):
            continue
        if scope == "security-events" and level == "write" and has_upload_sarif:
            continue
        errors.append(f"{rel}: {job_id}: disallowed permission {scope}: {level}")


def check_workflow(path: Path, errors: list[str]) -> None:
    rel = path.relative_to(ROOT)
    data = load_yaml(path, errors)
    if not isinstance(data, dict):
        errors.append(f"{rel}: workflow must be a YAML mapping")
        return

    triggers = data.get("on", data.get(True))
    allowed_triggers = ALLOWED_TRIGGERS.get(path.name, DEFAULT_TRIGGERS)
    if not isinstance(triggers, dict) or set(triggers) != allowed_triggers:
        errors.append(
            f"{rel}: triggers must be exactly {sorted(allowed_triggers)} "
            "(workflow_dispatch-only except declared reusable update validation)"
        )
    if "schedule" in allowed_triggers and isinstance(triggers, dict):
        schedule = triggers.get("schedule")
        if not isinstance(schedule, list) or not schedule:
            errors.append(f"{rel}: schedule must contain at least one cron entry")
        else:
            for entry in schedule:
                cron = entry.get("cron") if isinstance(entry, dict) else None
                if not isinstance(cron, str) or len(cron.split()) != 5:
                    errors.append(f"{rel}: invalid schedule cron entry: {entry!r}")
    if "workflow_call" in allowed_triggers and isinstance(triggers, dict):
        workflow_call = triggers.get("workflow_call")
        if not isinstance(workflow_call, dict):
            errors.append(f"{rel}: workflow_call inputs mapping is required")

    permissions = data.get("permissions")
    check_permissions(path, "workflow", permissions, False, errors)

    concurrency = data.get("concurrency")
    if not isinstance(concurrency, dict) or not isinstance(
        concurrency.get("group"), str
    ):
        errors.append(f"{rel}: top-level concurrency group is required")

    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        errors.append(f"{rel}: jobs mapping is required")
        return
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            errors.append(f"{rel}: {job_id}: job must be a mapping")
            continue
        # Reusable-workflow call jobs cannot set timeout-minutes in GitHub
        # Actions syntax; their called workflow jobs each declare timeouts.
        reusable_call = isinstance(job.get("uses"), str)
        if not reusable_call:
            timeout = job.get("timeout-minutes")
            if not isinstance(timeout, int) or timeout <= 0:
                errors.append(f"{rel}: {job_id}: positive timeout-minutes is required")
        steps = list(iter_steps({job_id: job}))
        has_upload_sarif = any(
            str(step.get("uses", "")).startswith("github/codeql-action/upload-sarif@")
            for _, step in steps
        )
        if "permissions" in job:
            check_permissions(
                path,
                job_id,
                job["permissions"],
                has_upload_sarif,
                errors,
                allow_publish_write=True,
            )
        for _, step in steps:
            uses = step.get("uses")
            if not isinstance(uses, str):
                continue
            if uses.startswith("./"):
                continue
            if not ACTION_REF_RE.fullmatch(uses):
                errors.append(
                    f"{rel}: {job_id}: action must be pinned to a full SHA: {uses}"
                )
            if uses.startswith("actions/checkout@"):
                with_block = step.get("with")
                if not isinstance(with_block, dict) or (
                    with_block.get("persist-credentials") is not False
                ):
                    errors.append(
                        f"{rel}: {job_id}: checkout must set persist-credentials: false"
                    )

    for lineno, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        match = USES_LINE_RE.match(line)
        if not match:
            continue
        uses, rest = match.groups()
        if uses.startswith("./"):
            continue
        if not VERSION_COMMENT_RE.search(rest):
            errors.append(
                f"{rel}:{lineno}: pinned action lacks a version comment: {uses}"
            )


def check_dependabot(errors: list[str]) -> None:
    path = ROOT / ".github" / "dependabot.yml"
    data = load_yaml(path, errors)
    if not isinstance(data, dict):
        errors.append(".github/dependabot.yml: must be a YAML mapping")
        return
    if data.get("version") != 2:
        errors.append(".github/dependabot.yml: version must be 2")
    updates = data.get("updates")
    if not isinstance(updates, list) or not updates:
        errors.append(".github/dependabot.yml: updates list is required")
        return
    allowed_intervals = {
        "daily",
        "weekly",
        "monthly",
        "quarterly",
        "semiannually",
        "yearly",
    }
    allowed_days = {
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }
    ecosystems: dict[str, dict[str, Any]] = {}
    for entry in updates:
        if not isinstance(entry, dict):
            errors.append(".github/dependabot.yml: update entry must be a mapping")
            continue
        ecosystem = entry.get("package-ecosystem")
        if not isinstance(ecosystem, str):
            errors.append(".github/dependabot.yml: package-ecosystem is required")
            continue
        ecosystems[ecosystem] = entry
        if entry.get("directory") != "/" and not entry.get("directories"):
            errors.append(
                f".github/dependabot.yml: {ecosystem}: directory/directories required"
            )
        schedule = entry.get("schedule")
        if (
            not isinstance(schedule, dict)
            or schedule.get("interval") not in allowed_intervals
        ):
            errors.append(
                f".github/dependabot.yml: {ecosystem}: valid schedule.interval required"
            )
        elif (
            schedule.get("day") is not None and schedule.get("day") not in allowed_days
        ):
            errors.append(f".github/dependabot.yml: {ecosystem}: invalid schedule.day")
        limit = entry.get("open-pull-requests-limit")
        if not isinstance(limit, int) or not 1 <= limit <= 10:
            errors.append(
                f".github/dependabot.yml: {ecosystem}: open-pull-requests-limit must be 1-10"
            )
        if "ignore" in entry:
            errors.append(
                f".github/dependabot.yml: {ecosystem}: unexpected ignore rule"
            )
        groups = entry.get("groups")
        if not isinstance(groups, dict) or not groups:
            errors.append(f".github/dependabot.yml: {ecosystem}: groups required")
        else:
            for group_name, group in groups.items():
                if not isinstance(group, dict):
                    errors.append(
                        f".github/dependabot.yml: {ecosystem}/{group_name}: mapping required"
                    )
                    continue
                patterns = group.get("patterns")
                if not isinstance(patterns, list) or not patterns:
                    errors.append(
                        f".github/dependabot.yml: {ecosystem}/{group_name}: patterns required"
                    )
                update_types = group.get("update-types")
                if not isinstance(update_types, list) or not set(update_types) <= {
                    "minor",
                    "patch",
                }:
                    errors.append(
                        f".github/dependabot.yml: {ecosystem}/{group_name}: only minor/patch grouping allowed"
                    )

    required = {"pip", "github-actions", "docker"}
    missing = sorted(required - set(ecosystems))
    if missing:
        errors.append(
            f".github/dependabot.yml: missing ecosystems: {', '.join(missing)}"
        )
    for ecosystem in required & set(ecosystems):
        if ecosystems[ecosystem].get("directory") != "/":
            errors.append(
                f".github/dependabot.yml: {ecosystem}: root directory must be /"
            )

    if not list(ROOT.glob("requirements*.txt")):
        errors.append("Dependabot pip config requires root requirements files")
    if not list(WORKFLOW_DIR.glob("*.y*ml")):
        errors.append("Dependabot github-actions config requires workflows")
    if not any(
        re.search(r"dockerfile", p.name, re.IGNORECASE)
        for p in ROOT.iterdir()
        if p.is_file()
    ):
        errors.append("Dependabot docker config requires a Dockerfile")


def check_policy_and_templates(errors: list[str]) -> None:
    policy_path = ROOT / ".github" / "SECURITY.md"
    if not policy_path.is_file():
        errors.append(".github/SECURITY.md: security policy is required")
    else:
        policy = policy_path.read_text(encoding="utf-8")
        for needle in (
            "security/advisories/new",
            "docs/SECURITY.md",
            "security/advisories",
        ):
            if needle not in policy:
                errors.append(f".github/SECURITY.md: missing reference to {needle}")
        if "mailto:" in policy:
            errors.append(".github/SECURITY.md: do not invent email contacts")

    template_path = ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml"
    data = load_yaml(template_path, errors)
    if not isinstance(data, dict):
        errors.append(".github/ISSUE_TEMPLATE/config.yml: must be a YAML mapping")
        return
    if data.get("blank_issues_enabled") is not True:
        errors.append(
            ".github/ISSUE_TEMPLATE/config.yml: keep ordinary blank issues enabled"
        )
    links = data.get("contact_links")
    if not isinstance(links, list):
        errors.append(".github/ISSUE_TEMPLATE/config.yml: contact_links required")
        return
    security_links = [
        link
        for link in links
        if isinstance(link, dict)
        and str(link.get("url", "")).endswith("/security/advisories/new")
    ]
    if not security_links:
        errors.append(
            ".github/ISSUE_TEMPLATE/config.yml: private vulnerability reporting link required"
        )


def check_ignore_files(errors: list[str]) -> None:
    requirements = {
        ".gitignore": ("secrets/", ".env", ".env.*", "*.pem", "*.key"),
        ".dockerignore": ("secrets", ".env", ".env.*", "*.pem", "*.key"),
    }
    for name, patterns in requirements.items():
        path = ROOT / name
        if not path.is_file():
            errors.append(f"{name}: required")
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            if pattern not in text.splitlines():
                errors.append(f"{name}: missing secret exclusion {pattern}")


def main() -> int:
    errors: list[str] = []
    workflows = sorted(WORKFLOW_DIR.glob("*.yml")) + sorted(WORKFLOW_DIR.glob("*.yaml"))
    if not workflows:
        errors.append(".github/workflows: no workflows found")
    for path in workflows:
        check_workflow(path, errors)
    check_dependabot(errors)
    check_policy_and_templates(errors)
    check_ignore_files(errors)
    if errors:
        print("\n".join(f"ERROR: {error}" for error in errors), file=sys.stderr)
        return 1
    print("GitHub security configuration checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
