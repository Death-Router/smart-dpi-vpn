import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_uninstall_keeps_premium_unit_suite():
    result = subprocess.run(
        ["bash", str(HERE / "test_uninstall_keeps_premium.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
