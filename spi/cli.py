"""spi command line: auto-discovers every module in spi/commands/."""
import argparse
import importlib
import pkgutil
import sys

from spi import commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spi")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for info in pkgutil.iter_modules(commands.__path__):
        module = importlib.import_module(f"{commands.__name__}.{info.name}")
        register = getattr(module, "register", None)
        if register is not None:
            register(subparsers)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
