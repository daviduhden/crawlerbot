# SimpleX Chat patches

No SimpleX Chat patches are currently required: crawlerbot builds upstream
SimpleX Chat unchanged at the commit pinned in `sources/simplex-chat.lock`.

If an upstream incompatibility makes a minimal patch unavoidable, place
unified-diff files named like `NNNN-short-description.patch` in this directory.
`scripts/ci/prepare-simplex-source.sh` applies `*.patch` files in filename
order on a fresh upstream checkout using strict `git apply --check` followed by
`git apply --index` (no fuzz, no reverse/partial application) and records each
patch's SHA-256 digest. Prefer, in order: official upstream API/CLI behavior,
changes in crawlerbot, official build/configuration options, crawlerbot
adapters, and only then a minimal upstream patch. Every patch must have a
technical justification, a specific removal condition and tests proving it
applies cleanly to the pinned and candidate revisions. Add a README entry for
each patch documenting purpose, affected files, internal dependencies, removal
condition, risk and privacy impact.
