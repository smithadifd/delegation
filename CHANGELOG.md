# Changelog

## Initial extraction

- Extracted the package that `lanes.manifest` lists from source commit
  `238d3cb9854e89b3796528c3db8ae79dfc7a5cd8`.
- Added core ownership, checked by `scripts/check-lanes-core.py`; an
  offline folder installer, `install.sh`, that does not pass its own check of
  the installed folder yet; and a hosted Linux and macOS test workflow,
  `.github/workflows/ci.yml`, whose jobs run only while the repository is
  public.

This records the extraction, not a release tag or a claim that the hosted
workflow has run or passed.
