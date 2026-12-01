"""Read-only location of retained historical outputs for evaluation."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def historical_fixture_root() -> Path:
    """Use the explicitly configured frozen corpus, or the working tree default."""
    configured = os.environ.get("SCIENTRA_HISTORICAL_FIXTURE_ROOT")
    if configured is None:
        return PROJECT_ROOT
    root = Path(configured)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("SCIENTRA_HISTORICAL_FIXTURE_ROOT must be an absolute directory")
    return root.resolve()
