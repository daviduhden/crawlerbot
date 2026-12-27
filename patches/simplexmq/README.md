# SimpleXMQ patches

No SimpleXMQ patches are currently required: crawlerbot pins and builds the
simplexmq commit declared by simplex-chat's `cabal.project` unchanged.

If a minimal patch becomes unavoidable, add `*.patch` files here; the strict
preparation flow in `scripts/ci/prepare-simplex-source.sh` checks and applies
them in deterministic filename order on a clean checkout and records their
SHA-256 digests. Do not patch protocols, cryptography, authorization or access
checks. Prefer upstream APIs, crawlerbot changes and official configuration
before maintaining a source patch. Add a README entry for each patch documenting
purpose, affected files, internal dependencies, removal condition, risk and
privacy impact. Note that prepared `simplexmq` patches currently feed
`smp-server` only, not the `simplex-chat` client build.
