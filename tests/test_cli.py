import subprocess
import sys


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "voiceguard", *args], capture_output=True, text=True
    )


def test_help_runs():
    result = run_cli("--help")
    assert result.returncode == 0
    assert "validate" in result.stdout
