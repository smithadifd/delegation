# Changelog

## Initial extraction

- Extracted the lanes package from source commit `d256e0417a8372d614782de114d3e232e71ec0a6`.
- Added projected core ownership, checked by `scripts/check-lanes-core.py`; an
  offline folder installer, `install.sh`, that does not pass its own check of
  the installed folder yet; and a hosted Linux and macOS test workflow,
  `.github/workflows/ci.yml`, whose jobs run only while the repository is
  public.

This records the extraction, not a release tag or a claim that the hosted
workflow has run or passed.
