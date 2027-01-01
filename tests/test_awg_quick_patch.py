import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_awg_quick_patch_unit_suite():
    result = subprocess.run(
        ["bash", str(HERE / "test_awg_quick_patch.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_prune_old_backups_unit_suite():
    result = subprocess.run(
        ["bash", str(HERE / "test_prune_backups.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_migrate_legacy_paths_unit_suite():
    result = subprocess.run(
        ["bash", str(HERE / "test_migrate_legacy_paths.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
