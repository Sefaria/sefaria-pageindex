#!/usr/bin/env python3
"""Download the library archives, check their sha256 sums and unpack them into this repository.

    python3 scripts/fetch-library.py --from <release url or folder> [category ...]
    python3 scripts/fetch-library.py --list --from <release url or folder>

With no category, every category is fetched. `common` (cards and schemas) is always fetched; add `links` for
get_links and `notes` for the flat notes file. Needs the `zstd` command. Standard library only.
The sums are read from release.sha256 in this repository, not from the download source.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RELEASE = "v0.2.0"       # the release that release.sha256 describes: the two change together
DEFAULT_FROM = os.environ.get("SPI_RELEASE_URL") or "https://github.com/Sefaria/sefaria-pageindex/releases/download/" + RELEASE


def sums() -> dict:
    out = {}
    for line in (REPO / "release.sha256").read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if name:
            out[name] = digest
    return out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def archive(name: str) -> str:
    if name == "notes":
        return "notes.jsonl.zst"
    return f"{name}.tar.zst" if name in ("common", "links") else f"library-{name}.tar.zst"


def fetch(source: str, name: str, cache: Path, want: str) -> Path:
    target = cache / name
    if target.exists() and sha256(target) == want:
        return target
    cache.mkdir(parents=True, exist_ok=True)
    part = cache / (name + ".part")
    if "://" in source:
        with urllib.request.urlopen(source.rstrip("/") + "/" + name, timeout=120) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
    else:
        shutil.copyfile(Path(source) / name, part)
    if sha256(part) != want:
        part.unlink()
        raise SystemExit(f"{name}: sha256 does not match release.sha256; nothing unpacked from it")
    part.replace(target)
    return target


def unpack(path: Path, dest: Path) -> None:
    proc = subprocess.Popen(["zstd", "-q", "-d", "-c", str(path)], stdout=subprocess.PIPE)
    with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
        tar.extractall(dest, filter="data")
    if proc.wait():
        raise SystemExit(f"zstd failed on {path.name}")


def write_cards(data: Path) -> int:
    """data/cards.jsonl = the cards of the works that are unpacked, so the service lists only what it holds."""
    have = {p.name[: -len(".scopes.json")] for p in (data / "scopes").glob("*.scopes.json")}
    cards = [json.loads(x) for x in (data / "cards.all.jsonl").read_text(encoding="utf-8").split("\n") if x.strip()]
    paths = [tuple(c.get("category_path") or []) for c in cards if c["level"] == "work" and c["slug"] in have]
    keep = []
    for c in cards:
        if c["level"] == "work":
            ok = c["slug"] in have
        elif c["level"] == "sub-scope":
            ok = c["work"].split(":", 1)[1] in have
        else:
            prefix = tuple(c.get("category_path") or [])
            ok = any(p[:1] == prefix[:1] for p in paths)
        if ok:
            keep.append(c)
    (data / "cards.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in keep),
                                      encoding="utf-8")
    return len(keep)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("names", nargs="*", help="category names (see --list), links, notes")
    ap.add_argument("--from", dest="source", default=DEFAULT_FROM, help="release URL or local folder")
    ap.add_argument("--list", action="store_true", help="print the archive names")
    a = ap.parse_args(argv)
    if not shutil.which("zstd"):
        raise SystemExit("the zstd command is needed")
    want = sums()
    categories = sorted(n[len("library-"):-len(".tar.zst")] for n in want if n.startswith("library-"))
    if a.list:
        print("\n".join(categories + ["links", "notes"]))
        return 0
    names = list(a.names) or categories + ["links", "notes"]
    unknown = [n for n in names if archive(n) not in want]
    if unknown:
        raise SystemExit(f"unknown: {unknown}; see --list")
    for name in dict.fromkeys(["common"] + names):
        path = fetch(a.source, archive(name), REPO / "build" / "release", want[archive(name)])
        if name == "notes":
            (REPO / "data").mkdir(exist_ok=True)
            subprocess.run(["zstd", "-q", "-d", "-f", str(path), "-o", str(REPO / "data" / "notes.all.jsonl")], check=True)
        else:
            unpack(path, REPO)
        print(f"unpacked {archive(name)}")
    print(f"cards: {write_cards(REPO / 'data')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
