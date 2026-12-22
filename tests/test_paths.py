import importlib
from pathlib import Path

from spi import paths

REPO = Path(__file__).resolve().parent.parent


def test_defaults_and_env_overrides(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.delenv("SPI_DATA_DIR", raising=False)
        m.delenv("SPI_BUILD_DIR", raising=False)
        importlib.reload(paths)
        assert paths.DATA_DIR == REPO / "data"
        assert paths.BUILD_DIR == REPO / "build"
        m.setenv("SPI_DATA_DIR", str(tmp_path / "d"))
        m.setenv("SPI_BUILD_DIR", str(tmp_path / "b"))
        importlib.reload(paths)
        assert paths.DATA_DIR == tmp_path / "d"
        assert paths.BUILD_DIR == tmp_path / "b"
    importlib.reload(paths)
