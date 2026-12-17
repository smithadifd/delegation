# Provenance and ownership

Extraction source commit: `d256e0417a8372d614782de114d3e232e71ec0a6`.

At that commit S, P is the lanes part, the ledger mirror restricted to
`skills/_lib/ledger`, and three support files: `skills/_lib/harness_root.py`,
`scripts/tests/fixtures/work_kind_parity/base-table.json` and
`skills/orchestrate/builder_return_check.py`. The lanes part includes
`scripts/lanes/tests/close_config.py` and the three JSON declarations in
`scripts/lanes/tests/fixtures/close-config/`. Selection comes from
the source's validated longest-prefix parts map, not recursive import guessing.

R is the repository shell: README.md, VENDORING.md, SECURITY.md, CHANGELOG.md,
LICENSE, install.sh, conftest.py, .github/workflows/ci.yml,
scripts/ci/min-tests.sh, scripts/check-lanes-core.py, core-vendor.pin,
.lanes-owned-manifest and .lanes-executables, which lists every exported file
with mode 100755, one sorted path per line. The exact export is P union R plus
lanes.manifest.

`core-vendor.pin` owns only the projected core set C within P, not the complete
upstream core repository. Core-owned bytes change upstream first, then arrive
through a verified pin update. `.lanes-owned-manifest` is sorted paths only:
it owns (P minus C) union R plus lanes.manifest, including the generated
manifests themselves. The two owners are disjoint and their union is the
complete exported file set. Runtime Git metadata and documented Python/test
caches are not payload.

`lanes.manifest` has `sha S` followed by sorted `blob path` lines. It records
P's immutable source provenance only. It is not an ownership list, does not
hash R, and must not be used to claim that a modified installed tree is intact.

Verify offline from a git checkout. Verifying an installed folder, which has no
Git metadata, does not work yet:

```sh
python3 -B scripts/check-lanes-core.py
```

Additionally verify the selected upstream core membership, tag, commit and
main ancestry against an existing core checkout:

```sh
python3 -B scripts/check-lanes-core.py --source "$CORE_SOURCE"
```

Exit 0 means verified, 1 means findings, and 2 means refused or unverifiable.
Do not interpret an unavailable source or missing prerequisite as success.
Regeneration uses all package objects and shell templates from the same
immutable S. Only this document and CHANGELOG.md substitute the
source SHA token; no whole-core scanner exemptions are inherited.
