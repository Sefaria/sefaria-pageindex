"""Helpers for the public gs://sefaria-export bucket: listings (cached) and paths."""
import subprocess
import os
from pathlib import Path

BUCKET = "gs://sefaria-export/"
HTTPS = "https://storage.googleapis.com/sefaria-export/"
DEFAULT_DATA = Path(os.environ.get("SPI_SOURCE_DIR") or Path(__file__).resolve().parents[1] / "build" / "source")


def parse_listing(text: str) -> dict:
    """Parse `gsutil ls -l` output into {relative_path: bytes} (TOTAL lines and prefixes skipped)."""
    out = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3 or not parts[0].isdigit() or not parts[2].startswith(BUCKET):
            continue
        out[parts[2][len(BUCKET):]] = int(parts[0])
    return out


def ls_l(pattern: str) -> str:
    """Run `gsutil ls -l <pattern>` and return stdout (streamed to a temp file, not held twice)."""
    res = subprocess.run(["gsutil", "ls", "-l", pattern], capture_output=True, text=True)
    if res.returncode != 0 and not res.stdout:
        raise RuntimeError(f"gsutil ls -l {pattern} failed: {res.stderr.strip()[:300]}")
    return res.stdout


def cached_listing(cache_file: Path, pattern: str, refresh: bool = False) -> dict:
    """Listing of `pattern`, cached as raw `gsutil ls -l` text in cache_file."""
    cache_file = Path(cache_file)
    if refresh or not cache_file.exists() or cache_file.stat().st_size == 0:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(ls_l(pattern), encoding="utf-8")
        tmp.replace(cache_file)
    return parse_listing(cache_file.read_text(encoding="utf-8"))


def json_listing(data_dir: Path = DEFAULT_DATA, refresh: bool = False) -> dict:
    return cached_listing(Path(data_dir) / "cache" / "json-listing.txt", BUCKET + "json/**", refresh)
