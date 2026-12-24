"""S5 — the post-install import seam (D2).

`install.sh --omp` exports a skill by symlinking the WHOLE
`skills/<name>/` directory (never `_lib/` itself, which carries no
`SKILL.md` and so is never a row in `install.sh`'s own `for skill_file in
"$skills_dir"/*/SKILL.md` loop). This test proves that a `.py` file reached
THROUGH such a symlink can still locate and load `skills/_lib/harness_root.py`
by the documented mechanism (`harness_root.py`'s own "IMPORT STRATEGY"
section) — `Path(__file__).resolve()` canonicalizes back to the physical
checkout, so `SKILLS_DIR / "_lib" / "harness_root.py"` finds the real file
with no dependency on `_lib/` having been separately symlinked anywhere.

The adapter that varies across this seam: a `.py` file reached directly
(the default-install / no-symlink case, exercised by every other test in
this directory) vs. the SAME file reached through a whole-directory symlink
(the `--omp` case). Both must resolve `SKILLS_DIR` to the one
physical `skills/` directory and load the one physical `harness_root.py`.

This test reaches the skill through its shipped `mirror_gap.py` and never
writes into the real checkout — the symlink lives entirely under `tmp_path`.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

# The real, physical `skills/` directory this test file itself lives under
# two levels below (`skills/_lib/tests/test_import_strategy.py` ->
# `skills/_lib/tests` -> `skills/_lib` -> `skills`).
REAL_SKILLS_DIR = Path(__file__).resolve().parents[2]
REAL_LIB_HARNESS_ROOT = REAL_SKILLS_DIR / "_lib" / "harness_root.py"


def _load_module_from_path(path: Path, name: str):
    """The same load-by-explicit-path shape `mirror_gap.py::_load_module`
    uses — a fresh, independent implementation (this test never imports
    `mirror_gap.py`), not a shared helper, so this test exercises exactly
    the mechanism a future skill call site would copy from the docstring.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_real_lib_harness_root_exists():
    # Sanity precondition for the rest of this suite: if this fails, the
    # symlink test below would pass for the wrong reason (a missing target
    # both direct and symlinked access would equally fail to find).
    assert REAL_LIB_HARNESS_ROOT.is_file()


def test_direct_access_resolves_the_physical_lib_file():
    """The default-install shape: no symlink at all, `.py` runs from the
    physical checkout. `HERE`/`SKILLS_DIR` computed exactly the way
    `mirror_gap.py` computes them.
    """
    HERE = REAL_LIB_HARNESS_ROOT.parent.parent / "chart-wave"  # any real skill dir
    SKILLS_DIR = HERE.parent
    lib_path = SKILLS_DIR / "_lib" / "harness_root.py"
    assert lib_path.resolve() == REAL_LIB_HARNESS_ROOT.resolve()


def test_whole_directory_symlink_still_resolves_the_physical_lib_file(tmp_path, monkeypatch):
    """The `--omp` export shape: `ln -s skills/<name>
    <export>/skills/<name>` (whole directory, matching `install.sh`'s own
    `ln -s "$source_dir" "$link_target"`), never `_lib/` itself.
    """
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    fake_export = tmp_path / "skills"
    fake_export.mkdir()
    real_chart_wave = REAL_SKILLS_DIR / "chart-wave"
    symlinked_skill = fake_export / "chart-wave"
    symlinked_skill.symlink_to(real_chart_wave)

    # A file INSIDE the symlinked directory, reached only through the symlink.
    symlinked_file = symlinked_skill / "mirror_gap.py"
    assert symlinked_file.is_file()

    # The documented mechanism: resolve() first, THEN walk up to `_lib/`.
    HERE = symlinked_file.resolve().parent
    SKILLS_DIR = HERE.parent
    lib_path = SKILLS_DIR / "_lib" / "harness_root.py"

    assert lib_path == REAL_LIB_HARNESS_ROOT
    # `_lib/` itself was never symlinked into the fake export — proving the
    # resolve-first mechanism does not depend on that.
    assert not (fake_export / "_lib").exists()

    module = _load_module_from_path(lib_path, "harness_root_via_symlink")
    config = {"harness_root": {"root": str(tmp_path / "example")}}
    assert module.resolve(config, cwd=tmp_path).root == tmp_path / "example"
    assert hasattr(module.resolve(config, cwd=tmp_path), "delivery")
    with pytest.raises(module.HarnessRootAbsent):
        module.resolve({}, cwd=tmp_path)


def test_symlinked_and_direct_load_are_behaviourally_identical(tmp_path):
    """Loading the module through the symlinked path and through the direct
    path must produce the same resolved output for the same input — the
    symlink changes nothing observable about the resolver's behaviour.
    """
    fake_export = tmp_path / "skills"
    fake_export.mkdir()
    (fake_export / "chart-wave").symlink_to(REAL_SKILLS_DIR / "chart-wave")
    symlinked_lib_path = (fake_export / "chart-wave" / "mirror_gap.py").resolve().parent.parent / "_lib" / "harness_root.py"

    direct = _load_module_from_path(REAL_LIB_HARNESS_ROOT, "harness_root_direct")
    via_symlink = _load_module_from_path(symlinked_lib_path, "harness_root_symlinked")

    # Two separately-loaded module objects produce two distinct `HarnessPaths`
    # classes (dataclass `__eq__` compares `type(self) is type(other)`), so
    # compare the field values, not dataclass identity.
    import dataclasses

    config = {"harness_root": {"root": str(tmp_path / "example")}}
    direct_fields = dataclasses.asdict(direct.resolve(config))
    symlink_fields = dataclasses.asdict(via_symlink.resolve(config))
    assert direct_fields == symlink_fields
