"""The shells that the tests of the scripts run."""
import os
import shutil
from pathlib import Path


def bash() -> str | None:
    """Bash, but on Windows the one of Git: the one in System32 starts WSL."""
    git = shutil.which("git")
    if os.name == "nt" and git:
        for path in (Path(git).parent / "bash.exe", Path(git).parents[1] / "bin/bash.exe"):
            if path.is_file():
                return str(path)
    return shutil.which("bash")
