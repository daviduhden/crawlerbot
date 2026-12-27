# Security Policy

## Supported versions

crawlerbot is developed on the `main` branch and does not maintain versioned
release lines. Security fixes target the current `main` branch; older commits,
forks, and downstream modifications are not separately maintained.

The scope includes the crawlerbot Python application, migrations, Dockerfiles,
Podman Compose topology, helper scripts, and GitHub Actions workflows in this
repository. SimpleX Chat and SimpleXMQ are pinned to compatible immutable
commits in `sources/*.lock` with SHA-256 build-file fingerprints, updated only
through `update-simplex.sh` or the validated `update-simplex.yml` workflow.

## Reporting a vulnerability

Use GitHub Private Vulnerability Reporting (enabled for this repository):

<https://github.com/daviduhden/crawlerbot/security/advisories/new>

You can also open the repository's **Security** tab and select **Report a
vulnerability**. This creates a private security advisory draft and notifies
the maintainer.

Do not open public issues, discussions, pull requests, or comments containing
vulnerability details. Do not include real operator secrets, databases, private
invitations, contacts, or personal data in a report; use synthetic fixtures or
redact sensitive values. Do not disclose the issue publicly before coordinated
disclosure.

A useful report includes:

- A summary of the vulnerability and the affected component, file, or commit.
- The environment (operating system, container runtime, database backend, and
  relevant configuration).
- Steps to reproduce or a minimal proof of concept using synthetic data.
- The impact and any known workaround or suggested fix.

Vulnerabilities in upstream SimpleX Chat or SimpleXMQ should also be reported
to the respective upstream project. Report them here as well when crawlerbot's
source pins, build, Tor-only topology, container configuration, or dashboard
integration expose or amplify the issue. Operational issues caused solely by
exposing the dashboard without configured authentication or a TLS reverse proxy
are deployment concerns, but report unsafe defaults or documentation that
encourage them.

For the project's threat model, guarantees, and residual risks, see
[docs/security/README.md](../docs/security/README.md). The legacy
`docs/SECURITY.md` path is kept as a redirect to this policy and the security
overview. For maintainer-facing GitHub security configuration details, see
[docs/development/repository-security.md](../docs/development/repository-security.md).

## Coordinated disclosure and security advisories

The maintainer handles reports privately through GitHub Security Advisories.
After initial review, the maintainer may request clarification or a
reproduction, create or update a draft advisory, and collaborate privately with
the reporter on a fix. No fixed response or remediation deadline is promised;
disclosure timing should be coordinated with the reporter.

A fix should be prepared and validated before publication. The maintainer
publishes the advisory once a fix is available, recording affected and patched
versions or commit SHAs. Because the project has no tagged releases, advisories
refer to the current `main` branch and the fixing commit SHA. GitHub can request
a CVE identifier through the advisory when appropriate and authorized.

Published advisories are listed at:

<https://github.com/daviduhden/crawlerbot/security/advisories>

### Maintainer procedure

1. Triage the private report in GitHub Security Advisories; do not move details
   into public issues, comments, logs, documentation or commits.
2. Use a draft security advisory and, when needed, its temporary private fork or
   a private branch to prepare the remediation. Do not include sensitive
   reproduction data in public workflow inputs or logs.
3. Validate the fix with relevant local static checks and manually dispatched
   CI runs. Do not weaken CI checks or bypass repository security rules.
4. Record the affected commit/version, patched commit/version, severity, CWE and
   impact in the advisory. Credit the reporter if they accept credit.
5. Publish the advisory only with explicit repository-owner authorization.
   Request a CVE through GitHub only when justified and explicitly authorized.
6. After publication, merge or publish the fix and keep commit messages,
   advisories and release notes (when releases are introduced) consistent.

Do not publish security advisories or request CVE identifiers without explicit
authorization from the repository owner.

## Dependencies and supply chain

- Direct Python runtime and development dependencies are pinned in
  `requirements.txt`, `requirements-web.txt`, and `requirements-dev.txt`.
  Dependabot version updates, Dependabot alerts/security updates, the dependency
  graph, and the manual CI `pip-audit` check cover dependency monitoring.
- GitHub Actions references are pinned to full commit SHAs with version
  comments; Dependabot updates them without switching to mutable tags.
- Container base images are pinned by digest in the Dockerfiles.
- SimpleX Chat and SimpleXMQ commits are immutable, compatibility-checked pins;
  review and update them through `update-simplex.sh` or the scheduled/manual
  `update-simplex.yml` workflow, which validates the full reusable CI matrix and
  publishes locks only from its separate least-privilege job.
- Do not suppress or ignore dependency or static-analysis findings without a
  documented technical justification.

For maintainer-facing repository security settings, workflow policy and
verification commands, see
[docs/development/repository-security.md](../docs/development/repository-security.md).
