import importlib
import sys

import pytest

from spi import commands
from spi.cli import main


def test_version(capsys):
    assert main(["version"]) == 0
    out = capsys.readouterr().out
    assert "d6edcddf39900033d955002a8afb56d9347b58a3" in out


def test_discovery(tmp_path, monkeypatch, capsys):
    (tmp_path / "hello_tmp.py").write_text(
        "def register(sp):\n"
        "    p = sp.add_parser('hello')\n"
        "    p.set_defaults(func=lambda a: 7)\n")
    monkeypatch.setattr(commands, "__path__", list(commands.__path__) + [str(tmp_path)])
    importlib.invalidate_caches()
    assert main(["hello"]) == 7
    sys.modules.pop("spi.commands.hello_tmp", None)


def test_unknown_subcommand():
    with pytest.raises(SystemExit) as e:
        main(["nope"])
    assert e.value.code != 0
