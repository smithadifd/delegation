"""Install isolated declaration inputs before pytest imports consumers."""
from pathlib import Path
import shutil
import tempfile

import pytest


def install(config_home):
    """Supply close documents now, or when the test creates its config folder."""
    target = Path(config_home) / "harness-core"
    if not target.is_dir():
        mkdir = Path.mkdir
        if not hasattr(mkdir, "_close_config_targets"):
            pending = set()

            def mkdir_and_install(path, *args, **kwargs):
                mkdir(path, *args, **kwargs)
                if path in pending:
                    pending.remove(path)
                    install(path.parent)

            mkdir_and_install._close_config_targets = pending
            Path.mkdir = mkdir_and_install
        Path.mkdir._close_config_targets.add(target)
        return
    fixtures = Path(__file__).parent / "fixtures" / "close-config"
    for name in ("close-evidence.json", "close-roots.json", "close-paths-meter.json"):
        shutil.copyfile(fixtures / name, target / name)


def configure(config):
    if hasattr(config, "_close_config"):
        return
    temporary = tempfile.TemporaryDirectory(prefix="close-config-")
    config.add_cleanup(temporary.cleanup)
    base = Path(temporary.name)
    base.joinpath("harness-core").mkdir()
    original_mkdir = Path.mkdir
    config.add_cleanup(lambda: setattr(Path, "mkdir", original_mkdir))
    install(base)
    environment = pytest.MonkeyPatch()
    environment.setenv("XDG_CONFIG_HOME", str(base))
    config.add_cleanup(environment.undo)
    config._close_config = base
