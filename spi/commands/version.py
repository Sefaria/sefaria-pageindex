from pathlib import Path

import spi


def pin() -> str:
    path = Path(__file__).resolve().parents[2] / "vendor" / "pageindex" / "PIN"
    return path.read_text(encoding="utf-8").splitlines()[0].strip()


def run(args) -> int:
    print(f"sefaria-pageindex {spi.__version__}")
    print(f"vendored PageIndex pin {pin()}")
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("version", help="print package version and vendored PageIndex pin")
    p.set_defaults(func=run)
