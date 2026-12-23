review_hygiene_checks() {
  if [ -n "${REVIEW_CONTRACT_FILE:-}" ] && [ ! -r "$REVIEW_CONTRACT_FILE" ]; then
    echo "review contract is not readable: $REVIEW_CONTRACT_FILE" >&2
    return 2
  fi

  local contract
  if [ -n "${REVIEW_CONTRACT_FILE:-}" ]; then
    contract=$(cat "$REVIEW_CONTRACT_FILE")
  else
    contract=$(printf '%s\n' "$claims" | sed -n '/^contract: v3$/,/^$/p')
  fi

  if ! printf '%s\n' "$contract" |
     grep -Eiv '(^|[^[:alpha:]])(do[[:space:]]+not|does[[:space:]]+not|never|no)[^[:cntrl:]]*strict[ -]xfail' |
     grep -Eiq '(require(s|d)?|mandate(s|d)?|must use)[[:space:]]+strict[ -]xfail|strict[ -]xfail[[:space:]]+(is[[:space:]]+)?required|xfail\(strict=True\)[[:space:]]+(is[[:space:]]+)?required|(require(s|d)?|mandate(s|d)?|must use)[[:space:]]+[^[:cntrl:]]*pytest[.]mark[.]xfail\(strict=True\)'; then
    printf '%s\n' '- Test hygiene: do not add xfail markers to avoid a failing test; report failures instead.'
  fi
  printf '%s\n' '- Importing suites: for every touched file, find each test that imports, sources or executes it (grep the repo), run that suite or state why not; and when the change moves or renames code, also run the suites that only run on main (clean-account, launchd-kit portable, readme-truth checks — find them in `.github/workflows/`) and do a no-argument dry run of any wrapper whose default-argument path changed.'

  local visibility
  if ! visibility=$(gh repo view "$repo" --json visibility --jq .visibility) ||
     [ "$visibility" = PUBLIC ]; then
    printf '%s\n' '- Public repository wording: check the PR body, commit messages, code comments, and documentation for internal coordination vocabulary; remove it from published text.'
  fi
}
