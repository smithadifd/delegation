# Provenance and ownership

Extraction source commit: `30653914f124311392d29b9db22ec29f8489c8bd`.

At that commit S, P is the lanes part, the ledger mirror restricted to
`skills/_lib/ledger`, and two support files: `skills/_lib/harness_root.py` and
`scripts/tests/fixtures/work_kind_parity/base-table.json`. The lanes part includes
`scripts/lanes/tests/close_config.py` and the three JSON declarations in
`scripts/lanes/tests/fixtures/close-config/`. Selection comes from
the source's validated longest-prefix parts map, not recursive import guessing.

R is the repository shell: README.md, VENDORING.md, SECURITY.md, CHANGELOG.md,
LICENSE, install.sh, conftest.py, .github/workflows/ci.yml, core-vendor.pin,
.lanes-owned-manifest, test-commands.json, scripts/run-package-tests.py and
scripts/check-lanes-core.py. The exact export is P union R plus lanes.manifest.
`scripts/check-lanes-core.py` is not in this repository yet, so the
verification commands below do not run.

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

Verify offline from a checkout or installed folder, without Git metadata:

These steps do not run yet: scripts/check-lanes-core.py lands with the upcoming work on hosted CI.

```sh
python3 -B scripts/check-lanes-core.py
```

Additionally verify the selected upstream core membership, tag, commit and
main ancestry against an existing core checkout:

These steps do not run yet: scripts/check-lanes-core.py lands with the upcoming work on hosted CI.

```sh
python3 -B scripts/check-lanes-core.py --source "$CORE_SOURCE"
```

Exit 0 means verified, 1 means findings, and 2 means refused or unverifiable.
Do not interpret an unavailable source or missing prerequisite as success.
Regeneration uses all package objects, shell templates and concrete inventory
from the same immutable S. Only this document and CHANGELOG.md substitute the
source SHA token; no whole-core scanner exemptions are inherited.
