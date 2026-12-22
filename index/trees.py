"""Tree building for Step 5 to extend: scope markdown -> PageIndex tree JSON, through the vendored parser only.

`build_tree(md_path)` runs the pinned `vendor/pageindex/page_index_md.md_to_tree` with no model, thinning off and
node ids on (`0000`, `0001`, ... in document order). Titles are the English refs; `line_num` is the 1-based heading
line, matching the scope's `<name>.sidecar.jsonl`. Node text is not stored (passages are read by line range).
`write_tree(md_path)` writes `<name>.tree.json` beside the markdown.
"""
import asyncio
import contextlib
import io
import json
import re
from pathlib import Path


def build_tree(md_path) -> dict:
    """The vendored md_to_tree result: {'doc_name', 'line_count', 'structure': [node, ...]}."""
    from vendor.pageindex.page_index_md import md_to_tree
    with contextlib.redirect_stdout(io.StringIO()):
        return asyncio.run(md_to_tree(str(md_path), if_thinning=False, if_add_node_summary="no",
                                      if_add_node_id="yes"))


def tree_path(md_path) -> Path:
    md_path = Path(md_path)
    return md_path.with_name(md_path.name[:-3] + ".tree.json") if md_path.name.endswith(".md") else \
        md_path.with_name(md_path.name + ".tree.json")


def write_tree(md_path) -> Path:
    out = tree_path(md_path)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(build_tree(md_path), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out)
    return out


def walk(structure, depth=1):
    """Yield (node, depth) in document order over a tree's `structure` list."""
    for n in structure:
        yield n, depth
        yield from walk(n.get("nodes", []), depth + 1)


# ---------------------------------------------------------------- Step 5: scope trees (ref identity, resumable)

TREE_VERSION = "1"


def sidecar_path(md_path) -> Path:
    md_path = Path(md_path)
    return md_path.with_name(md_path.name[:-3] + ".sidecar.jsonl")


def load_sidecar_rows(md_path) -> list:
    return [json.loads(l) for l in sidecar_path(md_path).read_text(encoding="utf-8").split("\n") if l.strip()]


def sidecar_source_hash(md_path):
    """source_sha256 of the sidecar's first row (read one line), or None when there is no sidecar."""
    p = sidecar_path(md_path)
    try:
        with open(p, encoding="utf-8") as f:
            first = f.readline()
        return json.loads(first).get("source_sha256") if first.strip() else None
    except (OSError, ValueError):
        return None


def tree_source_hash(tree_file):
    """The `source_sha256` a tree file was built from; read from the head of the file (it is the first key)."""
    try:
        with open(tree_file, "rb") as f:
            head = f.read(400).decode("utf-8", "replace")
    except OSError:
        return None
    m = re.search(r'"source_sha256":\s*"([0-9a-f]+)"', head)
    ver = re.search(r'"tree_version":\s*"([^"]*)"', head)
    return m.group(1) if m and ver and ver.group(1) == TREE_VERSION else None


def tree_is_current(md_path) -> bool:
    """Skip rule: the tree exists, is not older than its markdown, and was built from the same source hash."""
    md_path = Path(md_path)
    out = tree_path(md_path)
    try:
        if out.stat().st_mtime < md_path.stat().st_mtime:
            return False
    except OSError:
        return False
    want = sidecar_source_hash(md_path)
    return want is not None and tree_source_hash(out) == want


def attach_refs(structure, rows) -> int:
    """Add the sidecar `ref` (identity; node_id is positional) and `anchor` to each node, in document order.
    Raises ValueError when the parser's nodes and the sidecar rows disagree. Returns the node count."""
    flat = [n for n, _ in walk(structure)]
    if len(flat) != len(rows):
        raise ValueError(f"parser found {len(flat)} nodes, sidecar lists {len(rows)}")
    for n, r in zip(flat, rows):
        if n["line_num"] != r["line_start"] or n["title"] != r["ref"]:
            raise ValueError(f"node {n['title']!r}@{n['line_num']} != sidecar {r['ref']!r}@{r['line_start']}")
        n["ref"] = r["ref"]
        if r.get("anchor"):
            n["anchor"] = True
    return len(flat)


def _ordered(node: dict) -> dict:
    out = {"title": node["title"], "ref": node["ref"], "node_id": node["node_id"], "line_num": node["line_num"]}
    if node.get("anchor"):
        out["anchor"] = True
    if node.get("nodes"):
        out["nodes"] = [_ordered(k) for k in node["nodes"]]
    return out


def build_scope_tree(md_path) -> dict:
    """The vendored tree plus the sidecar refs, anchors and the source hash it was built from."""
    base = build_tree(md_path)
    rows = load_sidecar_rows(md_path)
    n = attach_refs(base["structure"], rows)
    return {"source_sha256": rows[0].get("source_sha256") if rows else None, "tree_version": TREE_VERSION,
            "doc_name": base["doc_name"], "line_count": base["line_count"], "nodes": n,
            "structure": [_ordered(x) for x in base["structure"]]}


def write_scope_tree(md_path) -> Path:
    """Write `<name>.tree.json` (compact) atomically. Every scope, stubs included (a stub is one node)."""
    out = tree_path(md_path)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(build_scope_tree(md_path), ensure_ascii=False, separators=(",", ":")) + "\n",
                   encoding="utf-8")
    tmp.replace(out)
    return out
