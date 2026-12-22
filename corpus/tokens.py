"""Hebrew/English chars-per-token measurement (tiktoken o200k_base) over real snapshot segments."""
import html
import json
import random
import re
from pathlib import Path

from corpus import select as sel
from corpus.snapshot import DEFAULT_DEST

NIKKUD = re.compile("[֑-ׇ]")
TAG = re.compile(r"<[^>]*>")
SAMPLE = 200
MIN_CHARS = 20


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG.sub("", s))).strip()


def segments(node):
    """Yield every string in a Sefaria `text` structure (nested lists / dicts)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for x in node:
            yield from segments(x)
    elif isinstance(node, dict):
        for x in node.values():
            yield from segments(x)


def file_segments(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [c for c in (clean(s) for s in segments(data.get("text", []))) if len(c) >= MIN_CHARS]


def sample_segments(paths, accept, n=SAMPLE, per_file=4, seed=0):
    """n accepted segments, spread over randomly ordered files (max per_file each)."""
    rng = random.Random(seed)
    paths = list(paths)
    rng.shuffle(paths)
    out = []
    for p in paths:
        try:
            segs = [s for s in file_segments(p) if accept(s)]
        except (OSError, ValueError):
            continue
        rng.shuffle(segs)
        out.extend(segs[:per_file])
        if len(out) >= n:
            break
    return out[:n]


def chars_per_token(segs, enc):
    chars = sum(len(s) for s in segs)
    toks = sum(len(enc.encode(s)) for s in segs)
    return chars / toks, chars, toks


def pick_paths(works, dest, side, prefixes):
    out = []
    for w in works:
        p = w[side]["path"]
        if p and tuple(w["categories"])[: len(prefixes[0])] in prefixes and (Path(dest) / p).exists():
            out.append(Path(dest) / p)
    return out


def run_tokens(dest=DEFAULT_DEST, config_dir=sel.CONFIG, report=sel.REPO / "reports" / "hebrew-tokens.md") -> int:
    import tiktoken

    enc = tiktoken.get_encoding("o200k_base")
    works = sel.read_list("all", config_dir)
    resolved = {w["title"]: w for w in json.loads(
        (Path(config_dir) / "works.resolved.json").read_text(encoding="utf-8"))["works"]}
    works = [resolved[t] for t, _ in works]
    tanakh = [("Tanakh",)]
    unvoc_pref = [("Talmud", "Bavli"), ("Halakhah", "Mishneh Torah"), ("Halakhah", "Shulchan Arukh")]
    he_tanakh = pick_paths(works, dest, "hebrew", tanakh)
    he_unvoc = []
    for pref in unvoc_pref:
        he_unvoc += pick_paths(works, dest, "hebrew", [pref])
    en_paths = []
    for pref in tanakh + unvoc_pref:
        en_paths += pick_paths(works, dest, "english", [pref])
    voc = sample_segments(he_tanakh, lambda s: bool(NIKKUD.search(s)))
    unvoc = sample_segments(he_unvoc, lambda s: not NIKKUD.search(s) and bool(re.search("[א-ת]", s)))
    en = sample_segments(en_paths, lambda s: bool(re.fullmatch(r"[\x00-\x7f‘’“”—– ]+", s)))
    rv, cv, tv = chars_per_token(voc, enc)
    ru, cu, tu = chars_per_token(unvoc, enc)
    re_, ce, te = chars_per_token(en, enc)
    lines = [
        "# Hebrew and English tokens per character (tiktoken o200k_base)",
        "",
        f"hebrew vocalised chars/token: {rv:.2f}",
        f"hebrew unvocalised chars/token: {ru:.2f}",
        f"english chars/token: {re_:.2f}",
        "",
        "## Sample sizes",
        "",
        f"- hebrew vocalised: {len(voc)} segments, {cv} chars, {tv} tokens (Tanakh source texts with nikkud)",
        f"- hebrew unvocalised: {len(unvoc)} segments, {cu} chars, {tu} tokens (Bavli, Mishneh Torah, Shulchan Arukh and commentaries, no nikkud)",
        f"- english: {len(en)} segments, {ce} chars, {te} tokens (English merged.json of the same corpora)",
        "",
        "## Method",
        "",
        "- Source: the pinned snapshot (see data/snapshot-MANIFEST.json); files chosen by the version rule in corpus/select.py.",
        f"- Up to 4 non-empty segments of at least {MIN_CHARS} chars per randomly ordered file (seed 0), until {SAMPLE} segments per language.",
        "- HTML tags stripped, entities unescaped, whitespace collapsed; ratio = total characters / total tokens over the sample.",
        "- Vocalised means the segment contains nikkud or cantillation marks (U+0591-U+05C7); unvocalised means none.",
        "",
    ]
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[2:5]))
    return 0
