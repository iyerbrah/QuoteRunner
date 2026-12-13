"""Which code is running: the git commit, read once at start-up."""

import os
import subprocess

from app.config import ROOT


def _commit() -> str:
    if os.getenv("GIT_COMMIT"):
        return os.getenv("GIT_COMMIT")[:7]
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


COMMIT = _commit()
