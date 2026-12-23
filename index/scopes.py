"""Scope tree and scope cards (Step 5): built by code from local metadata only, no model.

Levels (the plan's "Scope tree and splitting rule"): root, category (the top category of table_of_contents.json),
corpus (for example Torah, Bavli Seder Zeraim, Rishonim on Talmud), work, then sub-scope (a leaf scope that holds a
PageIndex tree, or a group of leaf scopes). Only leaf scopes hold a tree.

Inputs: the snapshot's table_of_contents.json and schemas, each work's `<slug>.scopes.json` and sidecars in
data/scopes/, the optional catalogue file and the shelves file (both read in place, sha256 recorded).

Card fields: id, level, en_title, he_title, category path, author, era, date, languages, ref range, segments,
tokens, top section titles, description (+ description_source). The description comes from the catalog description
(its one-sentence blurb) when a catalog book matches the work, else the Sefaria schema (index) description, else the
table_of_contents short description, else none. Category and corpus cards fall back to the shelf description.
"""
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

CATALOG = os.environ.get("SPI_CATALOGUE_FILE")   # optional: book descriptions to use on work cards
SHELVES = os.environ.get("SPI_SHELVES_FILE")       # optional: shelf descriptions to use on category cards
TOP_SECTIONS = 8
LEVELS = ["root", "category", "corpus", "work", "sub-scope"]


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- categories and corpus

def corpus_of(categories) -> str:
    """The corpus a work sits in: the second category (Torah, Mishneh Torah, Acharonim on Mishnah ...); for the Talmud
    the seder under Bavli / Yerushalmi ("Bavli Seder Zeraim"), or the commentary corpus below them ("Rishonim on
    Talmud"). A work with only a top category is its own corpus."""
    c = list(categories or [])
    if not c:
        return "Uncategorized"
    if len(c) == 1:
        return c[0]
    if c[0] == "Talmud" and c[1] in ("Bavli", "Yerushalmi") and len(c) >= 3:
        return f"{c[1]} {c[2]}" if len(c) == 3 else c[2]
    return c[1]


def top_category(categories) -> str:
    return categories[0] if categories else "Uncategorized"


# ---------------------------------------------------------------- descriptions

_HEB = re.compile(r"[א-ת]")


def norm_title(t: str) -> str:
    """Letters only (Hebrew without niqqud and punctuation marks), lower case, for catalog matching."""
    t = unicodedata.normalize("NFKD", t or "")
    return "".join(ch for ch in t if ch.isalnum() and not unicodedata.combining(ch)).lower()


def first_sentence(text: str, limit=300) -> str:
    text = re.sub(r"\s+", " ", (text or "").replace("*", "")).strip()
    if not text:
        return ""
    m = re.search(r"(?<=[.!?])\s+(?=[A-Zא-ת\"“'(])", text)
    s = text[: m.start()] if m else text
    if len(s) > limit:
        s = s[: limit - 1].rsplit(" ", 1)[0] + "…"
    return s.strip()


def catalog_blurb(item: dict) -> str:
    """The one-sentence blurb of a catalogue description (`Load when a question needs X (heb) by A: <blurb>. Page 1
    ...`), or '' when the description has no such part (the commentary form `Load when a question asks how ...`)."""
    d = re.sub(r"\s+", " ", (item.get("description") or "")).strip()
    if not d:
        return ""
    if d.startswith("Load when"):
        head, sep, rest = d.partition(": ")
        if not sep or len(head) > 400:
            return ""
        d = rest
    d = re.split(r"\s+Page 1 is\b|\s+Version:|\s+Ends with\b", d)[0]
    return first_sentence(d)


def catalog_index(items) -> dict:
    """{normalized Hebrew title: catalog item}. Keys: the item's own title (before ' · ') and the first Hebrew
    parenthetical of its description. The first item wins on a clash."""
    idx = {}
    for it in items or []:
        keys = {norm_title((it.get("title") or "").split(" · ")[0])}
        m = re.search(r"\(([^()]*[א-ת][^()]*)\)", it.get("description") or "")
        if m:
            keys.add(norm_title(m.group(1)))
        for k in keys:
            if k and _HEB.search(k):
                idx.setdefault(k, it)
    return idx


def work_description(he_title, schema_desc, toc_short, cat_idx) -> tuple:
    """(description, source) with source in catalogue | schema | toc | none."""
    it = cat_idx.get(norm_title(he_title)) if he_title else None
    if it:
        b = catalog_blurb(it)
        if b:
            return b, "catalogue"
    s = first_sentence(schema_desc)
    if s:
        return s, "schema"
    s = first_sentence(toc_short)
    if s:
        return s, "toc"
    return "", "none"


# ---------------------------------------------------------------- table of contents

def toc_index(toc) -> tuple:
    """(works, cats): works {title: {categories, heTitle, enShortDesc, order}} and cats {path tuple: node}, in
    document order. `order` is the position of the work in the table of contents."""
    works, cats = {}, {}

    def rec(nodes, path):
        for n in nodes:
            if "contents" in n and "title" not in n:
                p = path + (n.get("category", ""),)
                cats[p] = n
                rec(n["contents"], p)
            elif "title" in n:
                works.setdefault(n["title"], {"categories": list(path), "heTitle": n.get("heTitle", ""),
                                              "enShortDesc": n.get("enShortDesc", ""), "order": len(works)})

    rec(toc, ())
    return works, cats


def cat_description(path, cats, shelves_by_name) -> tuple:
    n = cats.get(tuple(path))
    if n:
        for key in ("enShortDesc", "enDesc"):
            s = first_sentence(n.get(key))
            if s:
                return s, "toc"
    if len(path) == 1 and path[0] in shelves_by_name:
        s = first_sentence(shelves_by_name[path[0]])
        if s:
            return s, "shelf"
    return "", "none"


# ---------------------------------------------------------------- sidecar summary

def sidecar_summary(path, top_n=TOP_SECTIONS) -> dict:
    """One pass over a sidecar: root row, leaf (segment) count, first and last leaf ref, the level-2 titles."""
    segs, first, last_leaf, tops, root, last = 0, None, None, [], None, None
    with open(path, "rb") as f:
        for i, line in enumerate(f):
            if not line.strip():
                continue
            if i == 0:
                root = json.loads(line)
            if b'"leaf": true' in line:
                segs += 1
                if first is None:
                    first = line
                last_leaf = line
            if len(tops) < top_n and b'"level": 2,' in line:
                tops.append(json.loads(line)["ref"])
            last = line
    out = {"segments": segs, "tokens": int(root["tok_est"]) if root else 0, "he_ref": root.get("he_ref", "") if root else "",
           "first_ref": json.loads(first)["ref"] if first else (root["ref"] if root else ""),
           "last_ref": json.loads(last_leaf)["ref"] if last_leaf else (root["ref"] if root else ""),
           "top_sections": tops}
    return out


# ---------------------------------------------------------------- the tree

def _node(id_, level, title, he_title="", **extra) -> dict:
    n = {"id": id_, "level": level, "title": title, "he_title": he_title}
    n.update(extra)
    n["children"] = []
    return n


def scope_parent_chain(rec_scopes, work_slug_) -> tuple:
    """{scope slug: parent slug in the work's sub-scope nesting}. A scope whose recorded parent is neither a scope nor
    the work gets the nearest ancestor found by trimming `--part`s of the slug; missing ancestors are group nodes."""
    slugs = {s["slug"] for s in rec_scopes}
    out = {}
    for s in rec_scopes:
        p = s.get("parent") or ""
        out[s["slug"]] = p if p and p != s["slug"] else work_slug_
    groups = {}
    for s in rec_scopes:
        p = out[s["slug"]]
        while p != work_slug_ and p not in slugs:
            if p not in groups:
                up = p.rsplit("--", 1)[0] if "--" in p else work_slug_
                groups[p] = up if up != p else work_slug_
            p = groups[p]
    return out, groups


def work_subtree(work_slug_, rec_scopes, summaries, work_node_id) -> list:
    """Sub-scope nodes of one work, nested by the scopes' parents. `summaries` {slug: sidecar_summary}."""
    parent_of, groups = scope_parent_chain(rec_scopes, work_slug_)
    nodes = {}
    for s in rec_scopes:
        sm = summaries.get(s["slug"], {})
        nodes[s["slug"]] = _node(
            f"scope:{s['slug']}", "sub-scope", s["title"], sm.get("he_ref", ""), slug=s["slug"], leaf=True,
            layout=s.get("layout", "default"), nodes_count=s["nodes"], depth=s["depth"],
            outline_tokens=s["outline_tokens"], file=s["file"])
    for g in groups:
        nodes[g] = _node(f"scope-group:{g}", "sub-scope", g, "", slug=g, leaf=False)
    top = []
    for slug, n in list(nodes.items()):
        p = parent_of.get(slug) or groups.get(slug)
        if p == work_slug_ or p not in nodes:
            top.append(n)
        else:
            nodes[p]["children"].append(n)
    return top


def depth_of(node) -> int:
    return 1 + max((depth_of(c) for c in node["children"]), default=0)


def compute_stats(root: dict, works: int, cards: int) -> dict:
    leaves = []

    def rec(n):
        if n.get("leaf"):
            leaves.append(n)
        for c in n["children"]:
            rec(c)

    rec(root)
    return {"levels": depth_of(root), "max_leaf_nodes": max((n["nodes_count"] for n in leaves), default=0),
            "max_outline_tokens": max((n["outline_tokens"] for n in leaves), default=0),
            "leaf_scopes": len(leaves), "works": works, "cards": cards}


# ---------------------------------------------------------------- cards

def work_card(work, schema, toc_work, scopes_rec, sums, cat_idx, catalog_by_he=None) -> dict:
    """Card of one work. `sums` = the sidecar summaries of the scopes that make up the work (default layout when it
    has one, else by-perek), in scopes.json order."""
    cats = list(work.get("categories") or toc_work.get("categories") or [])
    authors = schema.get("authors") or []
    he_title = schema.get("heTitle") or toc_work.get("heTitle", "")
    desc, src = work_description(he_title, schema.get("enDesc"), toc_work.get("enShortDesc"), cat_idx)
    langs = []
    if scopes_rec.get("he_version"):
        langs.append(scopes_rec.get("main_lang") or "he")
    if scopes_rec.get("en_version"):
        langs.append(scopes_rec.get("other_lang") or "en")
    top_sections = []
    for sm in sums:
        top_sections += sm.get("top_sections", [])
    date = ((schema.get("compDateString") or {}).get("en") or "").strip(" ()")
    return {
        "id": f"work:{scopes_rec['slug']}", "level": "work", "slug": scopes_rec["slug"],
        "en_title": work["title"], "he_title": he_title, "category_path": cats, "corpus": corpus_of(cats),
        "author": "; ".join(a.get("en", "") for a in authors if a.get("en")),
        "author_he": "; ".join(a.get("he", "") for a in authors if a.get("he")),
        "era": schema.get("era", ""), "date": date, "languages": langs,
        "ref_range": {"first": sums[0]["first_ref"] if sums else "", "last": sums[-1]["last_ref"] if sums else ""},
        "segments": sum(s["segments"] for s in sums), "tokens": sum(s["tokens"] for s in sums),
        "top_sections": top_sections[:TOP_SECTIONS], "scopes": len(scopes_rec["scopes"]),
        "stub": bool(scopes_rec.get("stub")), "description": desc, "description_source": src,
    }


def scope_card(rec, sm, work_card_) -> dict:
    return {
        "id": f"scope:{rec['slug']}", "level": "sub-scope", "slug": rec["slug"], "work": work_card_["id"],
        "en_title": rec["title"], "he_title": sm.get("he_ref", ""), "category_path": work_card_["category_path"],
        "author": work_card_["author"], "era": work_card_["era"], "languages": work_card_["languages"],
        "layout": rec.get("layout", "default"), "nodes": rec["nodes"], "outline_tokens": rec["outline_tokens"],
        "ref_range": {"first": sm.get("first_ref", ""), "last": sm.get("last_ref", "")},
        "segments": sm.get("segments", 0), "tokens": sm.get("tokens", 0), "top_sections": sm.get("top_sections", []),
        "description": work_card_["description"], "description_source": work_card_["description_source"],
    }


def aggregate_card(id_, level, title, he_title, path, wcards, desc, src) -> dict:
    return {"id": id_, "level": level, "en_title": title, "he_title": he_title, "category_path": list(path),
            "works": len(wcards), "segments": sum(c["segments"] for c in wcards),
            "tokens": sum(c["tokens"] for c in wcards), "description": desc, "description_source": src}


# ---------------------------------------------------------------- orchestration

def _default_scopes(rec) -> list:
    """The scopes that make up a work once: default layout if the work has it, else by-perek; alt trees excluded."""
    sc = rec["scopes"]
    d = [s for s in sc if s.get("layout") == "default"]
    return d or [s for s in sc if s.get("layout") == "by-perek"] or sc


def build_all(works, out_dir, snapshot, toc, catalog_items, shelves, progress=None) -> dict:
    """Return {'tree': root node, 'cards': [..], 'stats': {...}} for the work list."""
    from corpus import gen
    out_dir, snapshot = Path(out_dir), Path(snapshot)
    toc_works, toc_cats = toc_index(toc)
    cat_idx = catalog_index(catalog_items)
    shelves_by_name = {s["name"]: s.get("when", "") for s in (shelves or {}).get("shelves", [])}
    root = _node("root", "root", "Sefaria library", "ספריית ספריא")
    cats, corp = {}, {}
    cards, wcards_all = [], []
    for i, w in enumerate(works):
        rec = gen.read_scopes_json(out_dir, gen.work_slug(w["title"]))
        if rec is None or not rec.get("scopes"):
            continue
        sp_ = snapshot / gen.input_paths(w)["schema"]
        try:
            schema = json.loads(sp_.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            schema = {}
        tw = toc_works.get(w["title"], {})
        summaries = {s["slug"]: sidecar_summary(out_dir / s["sidecar"]) for s in rec["scopes"]}
        base = _default_scopes(rec)
        wc = work_card(w, schema, tw, rec, [summaries[s["slug"]] for s in base], cat_idx)
        wcards_all.append(wc)
        cp = wc["category_path"]
        top, corpus = top_category(cp), wc["corpus"]
        if top not in cats:
            cats[top] = _node(f"cat:{top}", "category", top, "", wcards=[])
            root["children"].append(cats[top])
        ck = (top, corpus)
        if ck not in corp:
            corp[ck] = _node(f"corpus:{top}/{corpus}", "corpus", corpus, "", wcards=[])
            cats[top]["children"].append(corp[ck])
        cats[top]["wcards"].append(wc)
        corp[ck]["wcards"].append(wc)
        wn = _node(wc["id"], "work", wc["en_title"], wc["he_title"], slug=wc["slug"], order=tw.get("order", 10 ** 6))
        wn["children"] = work_subtree(rec["slug"], rec["scopes"], summaries, wc["id"])
        corp[ck]["children"].append(wn)
        cards.append(wc)
        for s in rec["scopes"]:
            cards.append(scope_card(s, summaries[s["slug"]], wc))
        if progress and (i + 1) % 500 == 0:
            progress(i + 1)
    # aggregate cards for categories and corpora, in table_of_contents order
    for top, cn in cats.items():
        path = (top,)
        d, src = cat_description(path, toc_cats, shelves_by_name)
        he = (toc_cats.get(path) or {}).get("heCategory", "")
        cn["he_title"] = he
        cards.append(aggregate_card(cn["id"], "category", top, he, path, cn["wcards"], d, src))
        for ck, kn in [(k, v) for k, v in corp.items() if k[0] == top]:
            kp = (top, ck[1]) if (top, ck[1]) in toc_cats else (top,) + tuple(
                next((w["category_path"][1:3] for w in kn["wcards"]), ()))
            d2, src2 = cat_description(kp, toc_cats, shelves_by_name)
            he2 = (toc_cats.get(kp) or {}).get("heCategory", "")
            kn["he_title"] = he2
            cards.append(aggregate_card(kn["id"], "corpus", ck[1], he2, (top, ck[1]), kn["wcards"], d2, src2))
            kn["children"].sort(key=lambda x: (x.get("order", 0), x["title"]))
    for cn in cats.values():
        cn.pop("wcards", None)
        for kn in cn["children"]:
            kn.pop("wcards", None)
    stats = compute_stats(root, len(wcards_all), len(cards))
    return {"tree": root, "cards": cards, "stats": stats}


def write_outputs(result, data_dir, inputs: dict) -> tuple:
    data_dir = Path(data_dir)
    tree = {"version": 1, "levels": LEVELS, "inputs": inputs, "stats": result["stats"], "root": result["tree"]}
    tp, cp = data_dir / "scope_tree.json", data_dir / "cards.jsonl"
    for path, text in ((tp, json.dumps(tree, ensure_ascii=False, indent=1) + "\n"),
                       (cp, "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in result["cards"]))):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return tp, cp


def run_scopes(list_name="all", data_dir=None, out_dir=None) -> int:
    from corpus import gen
    from corpus.snapshot import DEFAULT_DEST, REPO_MANIFEST, works_for_list
    repo = gen.REPO
    data_dir = Path(data_dir) if data_dir else repo / "data"
    out_dir = Path(out_dir) if out_dir else gen.DEFAULT_OUT
    toc_path = DEFAULT_DEST / "table_of_contents.json"
    toc = json.loads(toc_path.read_text(encoding="utf-8"))
    catalog = json.loads(Path(CATALOG).read_text(encoding="utf-8")).get("items", []) if CATALOG else []
    shelves = json.loads(Path(SHELVES).read_text(encoding="utf-8")) if SHELVES else {}
    manifest = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    inputs = {
        "table_of_contents": {"sha256": manifest["files"]["table_of_contents.json"]["sha256"]},
        "snapshot_last_export": manifest.get("last_export"),
    }
    works = works_for_list(list_name)
    res = build_all(works, out_dir, DEFAULT_DEST, toc, catalog, shelves,
                    progress=lambda n: print(f"  {n} works", flush=True))
    tp, cp = write_outputs(res, data_dir, inputs)
    cards = res["cards"]
    wc = [c for c in cards if c["level"] == "work"]
    with_desc = sum(1 for c in wc if c["description"])
    st = res["stats"]
    print(f"scope tree: {tp} ({tp.stat().st_size/1e6:.1f} MB); cards: {cp} ({len(cards)})")
    print(f"works: {st['works']} leaf scopes: {st['leaf_scopes']} levels: {st['levels']} "
          f"max leaf nodes: {st['max_leaf_nodes']} max outline tokens: {st['max_outline_tokens']}")
    src = {}
    for c in wc:
        src[c["description_source"]] = src.get(c["description_source"], 0) + 1
    print(f"work cards with description: {with_desc} without: {len(wc) - with_desc} by source: {src}")
    return 0


# ---------------------------------------------------------------- spi size

LFS_SUFFIXES = (".md", ".jsonl", ".json", ".tsv", ".csv", ".txt")


def size_report(data_dir, out_path, free_path=None) -> dict:
    """Walk data/ (skipping .part/.tmp files): bytes by file type. Everything under data/ goes to LFS."""
    import shutil
    data_dir = Path(data_dir)
    by = {}
    total = 0
    for p in data_dir.rglob("*"):
        if not p.is_file() or p.name.endswith((".tmp", ".part")):
            continue
        name = p.name
        if name.endswith(".tree.json"):
            kind = ".tree.json"
        elif name.endswith(".sidecar.jsonl"):
            kind = ".sidecar.jsonl"
        elif name.endswith(".scopes.json"):
            kind = ".scopes.json"
        else:
            kind = p.suffix or "(none)"
        b = p.stat().st_size
        e = by.setdefault(kind, {"files": 0, "bytes": 0})
        e["files"] += 1
        e["bytes"] += b
        total += b
    free = shutil.disk_usage(free_path or data_dir).free
    lines = ["# Data size (Step 5)", "", f"lfs data GB: {total / 1e9:.3f}", f"free disk GB: {free / 1e9:.1f}", "",
             "Everything under `data/` would go to Git LFS (nothing is committed by this command).", "",
             "| file type | files | GB |", "|---|---:|---:|"]
    for k, v in sorted(by.items(), key=lambda kv: -kv[1]["bytes"]):
        lines.append(f"| {k} | {v['files']} | {v['bytes'] / 1e9:.3f} |")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"total_gb": total / 1e9, "free_gb": free / 1e9, "by": by}
