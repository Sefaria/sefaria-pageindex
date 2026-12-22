"""Where the repo's data and rebuildable output live. Both can be moved with an environment variable."""
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _dir(var: str, default: str) -> Path:
    value = os.environ.get(var)
    return Path(value).expanduser().resolve() if value else REPO / default


DATA_DIR = _dir("SPI_DATA_DIR", "data")
BUILD_DIR = _dir("SPI_BUILD_DIR", "build")
