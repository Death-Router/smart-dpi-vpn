import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "packaging" / "scripts" / "preflight-stage2.sh"


@pytest.mark.skipif(shutil.which("bash") is None, reason="нет bash")
def test_preflight_stage2_syntax():
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="нет bash")
def test_preflight_stage2_unit_suite():
    result = subprocess.run(
        ["bash", str(HERE / "test_preflight_stage2.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
