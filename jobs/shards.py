"""spi shards: write data/shards/<scope>/<n>.in.json, bottom-up, core-first, resumable."""
from __future__ import annotations

import json
import os
from pathlib import Path

from jobs import gates
from jobs.common import (MAX_BYTES, MAX_NODES, MAX_TOKENS, Scope, count_tokens, selection, sha, shards_root)

SNIPPET_CHARS = 400


def _notes(scope: Scope, ref: str) -> list[dict]:
    """catalogue notes (the `note` field set by a catalogue import) on the node itself and its direct children.

    Hints are context for the summariser; they are never copied into `summary`."""
    out = []
    for c in [ref, *scope.children(ref)]:
        h = scope.nodes[c].get("note")
        if isinstance(h, str) and h.strip():
            out.append({"ref": c, "note": h})
    return out


def notes_sha(rows: list[dict]) -> str:
    return sha([[h["ref"], h["note"]] for r in rows for h in r.get("notes", [])])


def _stand_in(scope: Scope, ref: str) -> dict:
    note = scope.nodes[ref].get("note")
    if isinstance(note, str) and note.strip():
        return {"ref": ref, "note": note}
    return {"ref": ref, "text": scope.text(ref)[:SNIPPET_CHARS], "truncated": True}


def _row(scope: Scope, ref: str, accepted: dict, resolved: set) -> dict:
    children = []
    for c in scope.children(ref):
        if scope.summarisable(c):
            if c in accepted:
                children.append({"ref": c, "summary": accepted[c]})
            else:      # on the failed-rows list: its note, or a short snippet, never the whole text
                children.append(_stand_in(scope, c))
        else:
            children.append({"ref": c, "text": scope.text(c)})
    row = {"ref": ref, "title": scope.side[ref].get("he_ref") or ref, "children": children, "notes": _notes(scope, ref)}
    return _fit(row)


def _size(row) -> tuple[int, int]:
    s = json.dumps(row, ensure_ascii=False)
    return count_tokens(s), len(s.encode("utf-8"))


def _fit(row: dict) -> dict:
    """A single node larger than a whole shard has its child texts cut evenly so the row fits the caps."""
    toks, nbytes = _size(row)
    if toks <= MAX_TOKENS and nbytes <= MAX_BYTES:
        return row
    texts = [c for c in row["children"] if c.get("text")]
    scale = min(MAX_TOKENS / toks, MAX_BYTES / nbytes) * 0.9
    for c in texts:
        keep = max(200, int(len(c["text"]) * scale))
        if keep < len(c["text"]):
            c["text"] = c["text"][:keep]
            c["truncated"] = True
    for _ in range(6):
        toks, nbytes = _size(row)
        if toks <= MAX_TOKENS and nbytes <= MAX_BYTES:
            break
        for c in texts:
            c["text"] = c["text"][:max(50, int(len(c["text"]) * 0.7))]
            c["truncated"] = True
    return row


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _pack(rows: list[dict]) -> list[list[dict]]:
    shards, cur, ct, cb = [], [], 0, 0
    for r in rows:
        t, b = _size(r)
        if cur and (len(cur) >= MAX_NODES or ct + t > MAX_TOKENS or cb + b > MAX_BYTES):
            shards.append(cur)
            cur, ct, cb = [], 0, 0
        cur.append(r)
        ct += t
        cb += b
    if cur:
        shards.append(cur)
    return shards


def make_scope(slug: str, shards_dir: Path | None = None, scopes_dir=None, states: dict | None = None) -> dict:
    """Write the missing shard inputs of one scope. Returns counts."""
    scope = Scope(slug, scopes_dir)
    sdir = (Path(shards_dir) if shards_dir else shards_root()) / slug
    sdir.mkdir(parents=True, exist_ok=True)
    existing = {}
    for n in gates.shard_ids(sdir):
        existing[n] = gates.read_json(sdir / f"{n}.in.json")
    covered = {r["ref"] for inp in existing.values() if inp for r in inp["rows"]}
    rewritten = 0
    for n, inp in existing.items():      # stale notes: rewrite this input and drop only its output
        if not inp:
            continue
        for r in inp["rows"]:
            if r["ref"] in scope.nodes:
                r["notes"] = _notes(scope, r["ref"])
        new_sha = notes_sha(inp["rows"])
        if new_sha != inp.get("notes_sha"):
            inp["notes_sha"] = new_sha
            _write(sdir / f"{n}.in.json", inp)
            (sdir / f"{n}.out.json").unlink(missing_ok=True)
            gates.state_path(sdir, n).unlink(missing_ok=True)
            rewritten += 1
    accepted, resolved = gates.accepted_state(scope, sdir, states)
    memo: dict = {}
    todo: dict[int, list[str]] = {}
    for ref in scope.order:
        if ref in covered or not scope.summarisable(ref):
            continue
        kids = [c for c in scope.children(ref) if scope.summarisable(c)]
        if all(c in resolved for c in kids):
            todo.setdefault(scope.height(ref, memo), []).append(ref)
    nxt = max(existing, default=0) + 1
    wrote = 0
    for h in sorted(todo):
        rows = [_row(scope, ref, accepted, resolved) for ref in todo[h]]
        for chunk in _pack(rows):
            _write(sdir / f"{nxt}.in.json", {"scope": slug, "shard": nxt, "level": h,
                                              "notes_sha": notes_sha(chunk), "rows": chunk})
            nxt += 1
            wrote += 1
    return {"scope": slug, "wrote": wrote, "existing": len(existing), "rewritten": rewritten,
            "levels": sorted(todo)}


def make_selection(slugs, shards_dir=None, scopes_dir=None) -> list[dict]:
    return [make_scope(s, shards_dir, scopes_dir) for s in slugs]


def run(args) -> int:
    res = make_selection(selection(args))
    w = sum(r["wrote"] for r in res)
    if len(res) == 1:
        r = res[0]
        print(f"{r['scope']}: wrote {r['wrote']} shard(s), kept {r['existing']}, rewritten {r['rewritten']}")
    print(f"scopes: {len(res)} wrote: {w} shards")
    return 0
