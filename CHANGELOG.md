# Changelog

## Initial extraction

- Extracted the package that `lanes.manifest` lists from source commit
  `94047ecaf6299ed6a3718cf0f8ae2e320fe9f893`.
- Added core ownership, checked by `scripts/check-lanes-core.py`; an
  offline folder installer, `install.sh`, that does not pass its own check of
  the installed folder yet; and a hosted Linux and macOS test workflow,
  `.github/workflows/ci.yml`, whose jobs run only while the repository is
  public.

This records the extraction, not a release tag or a claim that the hosted
workflow has run or passed.
