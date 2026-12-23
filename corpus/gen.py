"""Markdown + sidecar generator: one Sefaria work -> PageIndex-ready scopes (see corpus/split.py for the caps).

Markdown rules (plan "Markdown rules"):
  * `# <scope title>` on line 1; only ATX `#` headings at contiguous levels; the heading text is the English ref.
  * the main text is the work's original where the export has it. For most works that is Hebrew or Aramaic and the
    second text is English. A book written in another language has that text first (works.resolved.json: `lang` of
    the "hebrew" entry, which is the main text whatever its language) and a translation second. The fields named
    he_* and en_* of the sidecar are those of the main and of the second text.
  * a leaf body = the cleaned Hebrew paragraph, a blank line, the cleaned English paragraph (a language that is
    empty is dropped; a leaf exists when either is non-empty). Every body paragraph is ONE line.
  * cleaning: English inline footnotes (`<sup class="footnote-marker">` and `<i class="footnote">` incl. nested tags)
    removed, block tags / <br> become spaces, other tags stripped, entities unescaped, whitespace collapsed.
  * ESCAPE: a body line the vendored parser (or a markdown reader) would misread gets a leading backslash `\\`:
    a line that is only `-`s or `=`s (setext), a standalone `**bold**` line (starts and ends with `**`), a line
    starting with `#`, a line starting with ``` or ~~~. `\\` is not special to the parser, so the line becomes plain
    text of the node. he_chars / en_chars count the text before escaping.

Sidecar (one JSON line per node, document order): ref, he_ref, level, line_start, line_end (1-based inclusive, the
heading line included, the range runs to the end of the node's subtree; the root is 1..N), he_chars, en_chars
(internal nodes = sums of leaves), tok_est (estimated text tokens, see corpus/split.py), leaf, anchor (only written
when true: a commentary verse-anchor node, never summarised), he_version, en_version, source_sha256.
"""
import gc
import hashlib
import html
import itertools
import json
import os
import re
import time
from pathlib import Path

from corpus import fill as fl
from corpus import split as sp
from corpus import validate as val
from corpus.snapshot import DEFAULT_DEST, REPO_MANIFEST
from corpus.split import Node

GEN_VERSION = "4"
REPO = sp.REPO
DEFAULT_OUT = REPO / "data" / "scopes"

# ---------------------------------------------------------------- text cleaning

_BLOCK = re.compile(r"</?(?:p|div|li|ul|ol|h[1-6]|tr|td|table|blockquote)\b[^>]*>|<br\s*/?>", re.I)
_TAG = re.compile(r"<[^>]*>")
_WS = re.compile(r"\s+")
_SUP_FN = re.compile(r'<sup\b[^>]*class="[^"]*footnote-marker[^"]*"[^>]*>.*?</sup>', re.S)
_I_TAG = re.compile(r"<i\b[^>]*>|</i\s*>")
_FN_OPEN = re.compile(r'<i\b[^>]*class="[^"]*\bfootnote\b[^"]*"[^>]*>')


def _strip_footnote_bodies(s: str) -> str:
    """Remove every `<i class="footnote">...</i>`, balancing nested <i> tags."""
    while True:
        m = _FN_OPEN.search(s)
        if not m:
            return s
        depth, end = 1, None
        for t in _I_TAG.finditer(s, m.end()):
            depth += -1 if t.group(0).startswith("</") else 1
            if depth == 0:
                end = t.end()
                break
        s = s[:m.start()] + (s[end:] if end is not None else "")


def clean_text(s) -> str:
    if not s or not isinstance(s, str):
        return ""
    s = _SUP_FN.sub("", s)
    s = _strip_footnote_bodies(s)
    s = _BLOCK.sub(" ", s)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    return _WS.sub(" ", s).strip()


_SETEXT = re.compile(r"^(?:-+|=+)$")


def needs_escape(line: str) -> bool:
    t = line.strip()
    return bool(_SETEXT.match(t) or (len(t) > 4 and t.startswith("**") and t.endswith("**"))
                or t.startswith("#") or t.startswith("```") or t.startswith("~~~"))


def escape_body(line: str) -> str:
    return "\\" + line.lstrip() if needs_escape(line) else line


# ---------------------------------------------------------------- Hebrew numerals and labels

_ONES = ["", "א", "ב", "ג", "ד", "ה", "ו", "ז", "ח", "ט"]
_TENS = ["", "י", "כ", "ל", "מ", "נ", "ס", "ע", "פ", "צ"]
_HUND = ["", "ק", "ר", "ש", "ת"]


def _gematria(n: int) -> str:
    s = ""
    while n >= 400:
        s += "ת"
        n -= 400
    s += _HUND[n // 100]
    n %= 100
    if n == 15:
        s += "טו"
    elif n == 16:
        s += "טז"
    else:
        s += _TENS[n // 10] + _ONES[n % 10]
    return s


def hebrew_numeral(n: int) -> str:
    """1 -> א׳, 15 -> ט״ו, 119 -> קי״ט (gematria with geresh / gershayim, as Sefaria prints Hebrew refs)."""
    if n <= 0:
        return str(n)
    th, rest = divmod(n, 1000)
    out = ""
    if th:
        out = _gematria(th) + "׳"
        if not rest:
            return out
    g = _gematria(rest)
    if len(g) == 1:
        return out + g + "׳"
    return out + g[:-1] + "״" + g[-1]


def label(atype: str, i: int) -> tuple:
    """(English, Hebrew) label of 0-based index i for a Sefaria addressType.
    Talmud: index i is daf i//2+1, amud a (even) or b (odd): 2a = index 2; Hebrew `ב׳ א` / `ב׳ ב` (daf numeral, then
    the amud letter א or ב). Everything else is the 1-based number."""
    if atype == "Talmud":
        daf = i // 2 + 1
        side = "a" if i % 2 == 0 else "b"
        return f"{daf}{side}", f"{hebrew_numeral(daf)} {'א' if side == 'a' else 'ב'}"
    return str(i + 1), hebrew_numeral(i + 1)


def node_titles(snode: dict) -> tuple:
    en = he = ""
    for t in snode.get("titles") or []:
        if t.get("primary"):
            if t.get("lang") == "en" and not en:
                en = t["text"]
            elif t.get("lang") == "he" and not he:
                he = t["text"]
    return en or snode.get("title") or snode.get("key") or "", he or snode.get("heTitle") or ""


# ---------------------------------------------------------------- inputs

def schema_filename(title: str) -> str:
    return "schemas/" + title.replace(" ", "_") + ".json"


class Inputs:
    def __init__(self, work, schema, he, en, shas, he_version, en_version, fills=None):
        self.work = work
        self.title = work["title"]
        self.schema = schema
        self.he = he
        self.en = en
        self.shas = shas
        self.he_version = he_version
        self.en_version = en_version
        self.fills = fills or {}       # {"hebrew"|"english": {path, sha256, added, mismatch, duplicate}}
        self.source_sha256 = source_hash(shas, self.fills)


def source_hash(shas: dict, fills: dict) -> str:
    """Hash of the inputs of a work; merged fill files join it only when the work has them."""
    parts = [shas["hebrew"] or "-", shas["english"] or "-", shas["schema"] or "-"]
    parts += [f"fill-{k}:{p['sha256']}" for k in ("hebrew", "english") if k in fills for p in fl.pins(fills[k])]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def input_file(snapshot, rel) -> Path:
    """The snapshot copy of an input, else the copy in the merged cache (works added after the snapshot)."""
    p = Path(snapshot) / rel
    return p if p.exists() else fl.cache_dir() / rel


def input_shas(work, snapshot, manifest, fills_cfg) -> dict:
    files = manifest.get("files", {})
    extra = fills_cfg.get("files", {})
    return {k: ((files.get(v, {}).get("sha256") or extra.get(v)) if v else None)
            for k, v in input_paths(work, snapshot).items()}


def load_manifest(snapshot=DEFAULT_DEST) -> dict:
    p = Path(snapshot) / "MANIFEST.json"
    if not p.exists():
        p = REPO_MANIFEST
    return json.loads(p.read_text(encoding="utf-8"))


def input_paths(work, snapshot=DEFAULT_DEST) -> dict:
    s = Path(snapshot)
    return {
        "schema": schema_filename(work["title"]),
        "hebrew": work["hebrew"]["path"],
        "english": work["english"]["path"],
    }


def languages(work) -> dict:
    """{main_lang, other_lang} of a work whose main text is not Hebrew or Aramaic; empty for every other work."""
    main = work["hebrew"].get("lang")
    return {"main_lang": main, "other_lang": work["english"].get("lang", "en") if work["english"]["path"] else None
            } if main else {}


def _read_text(snapshot, rel):
    if not rel:
        return None
    p = input_file(snapshot, rel)
    if not p.exists():
        raise FileNotFoundError(f"{p} (declared in works.resolved.json)")
    return json.loads(p.read_text(encoding="utf-8")).get("text")


def load_inputs(work, snapshot=DEFAULT_DEST, manifest=None) -> Inputs:
    manifest = manifest if manifest is not None else load_manifest(snapshot)
    paths = input_paths(work, snapshot)
    sp_ = input_file(snapshot, paths["schema"])
    if not sp_.exists():
        raise FileNotFoundError(str(sp_))
    try:
        schema = json.loads(sp_.read_text(encoding="utf-8"))
    except ValueError:
        if paths["hebrew"] or paths["english"]:
            raise
        # an unreadable schema of a work with no text at all (the export's `Sheet`): a stub needs no schema
        schema = {"title": work["title"], "heTitle": "", "schema": {"nodeType": "JaggedArrayNode", "depth": 1}}
    fills_cfg = fl.load_fills()
    shas = input_shas(work, snapshot, manifest, fills_cfg)
    text = {lang: _read_text(snapshot, paths[lang]) for lang in ("hebrew", "english")}
    fills = {}
    for lang, entry in fills_cfg["works"].get(work["title"], {}).items():
        done = []
        for pin in fl.pins(entry):
            raw = (fl.cache_dir() / pin["path"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != pin["sha256"]:
                raise ValueError(f"{pin['path']}: cached fill file differs from config/fills.json")
            text[lang], stats, _, _ = fl.fill(text[lang], json.loads(raw).get("text"), clean_text,
                                              pin.get("version", "merged"))
            done.append({**pin, **stats})
        if any(d["added"] for d in done):
            fills[lang] = done if isinstance(entry, list) else done[0]
    hv = work["hebrew"]["versionTitle"]
    he_version = {"<merged>": "merged", "<none>": None}.get(hv, hv)
    if "hebrew" in fills and he_version is None:
        he_version = "merged"
    en_version = work["english"].get("versionTitle", "merged") if paths["english"] or "english" in fills else None
    return Inputs(work, schema, text["hebrew"], text["english"], shas, he_version, en_version, fills)


# ---------------------------------------------------------------- tree building

def flatten(text, path=(), out=None) -> dict:
    """{index path: cleaned non-empty string} from a nested list of strings."""
    out = {} if out is None else out
    if isinstance(text, str):
        c = clean_text(text)
        if c:
            out[path] = fl.Filled.of(c, text.version) if isinstance(text, fl.Filled) else c
    elif isinstance(text, list):
        for i, x in enumerate(text):
            flatten(x, path + (i,), out)
    return out


def anchor_length(snode: dict, commentary: bool):
    """Path length of the verse-anchor level of a commentary array (the level whose children are the comments)."""
    d = snode.get("depth") or 1
    if not commentary or d < 2:
        return None
    types = snode.get("addressTypes") or []
    at = types[d - 2] if len(types) >= d - 1 else "Integer"
    if at in ("Perek", "Talmud", "Volume", "Section"):
        return None
    if d >= 3 or at in ("Pasuk", "Mishnah"):
        return d - 1
    return None


def attach_array(target: Node, base_ref: str, base_he: str, snode: dict, he_t, en_t, commentary: bool, warnings):
    """Hang the sections and segments of one JaggedArrayNode under `target` (refs rebuilt from addressTypes)."""
    types = snode.get("addressTypes") or []
    hm, em = flatten(he_t), flatten(en_t)
    anchor_len = anchor_length(snode, commentary)

    def lab(path):
        return [label(types[i] if i < len(types) else "Integer", x) for i, x in enumerate(path)]

    def make(path, leaf):
        ls = lab(path)
        rel = ":".join(a for a, _ in ls)
        he_rel = ":".join(b for _, b in ls)
        n = Node(ref=f"{base_ref} {rel}", he_ref=(f"{base_he} {he_rel}" if base_he else ""), kind="seq",
                 rel=rel, he_rel=he_rel, slug_part=sp.slugify(rel.replace(":", ".")))
        if leaf:
            n.leaf = True
        elif anchor_len is not None and len(path) == anchor_len:
            n.anchor = True
        return n

    stack = []          # [(prefix, node)] of open ancestors
    last_leaf = None    # (path, node, parent)
    for p in sorted(set(hm) | set(em)):
        parent = target
        for k in range(1, len(p)):
            pref = p[:k]
            if len(stack) >= k and stack[k - 1][0] == pref:
                node = stack[k - 1][1]
            else:
                del stack[k - 1:]
                if last_leaf and last_leaf[0] == pref:
                    # a segment that also has deeper segments: keep the deeper ones, drop the text
                    last_leaf[2].kids.remove(last_leaf[1])
                    warnings.append(f"{base_ref} {':'.join(a for a, _ in lab(pref))}: text dropped, "
                                    f"the same position also holds deeper segments")
                    last_leaf = None
                node = make(pref, False)
                parent.kids.append(node)
                stack.append((pref, node))
            parent = node
        del stack[len(p) - 1:]
        leaf = make(p, True)
        leaf.he, leaf.en = hm.get(p, ""), em.get(p, "")
        leaf.he_fill, leaf.en_fill = getattr(leaf.he, "version", ""), getattr(leaf.en, "version", "")
        parent.kids.append(leaf)
        last_leaf = (p, leaf, parent)


def _has_text(v) -> bool:
    if isinstance(v, str):
        return bool(clean_text(v))
    if isinstance(v, list):
        return any(_has_text(x) for x in v)
    if isinstance(v, dict):
        return any(_has_text(x) for x in v.values())
    return False


def _pick(text, child, sibling_titles=frozenset()) -> tuple:
    """(sub-text, key used) of a child node in a schema node's text dict. The export keys the dict by the node's
    primary English title ("" for the default node); the schema `key` is the fallback (they differ for Tanya)."""
    if not isinstance(text, dict):
        return None, None
    if child.get("default"):
        return text.get(""), ("" if "" in text else None)
    title = node_titles(child)[0]
    for k in (title, child.get("key")):
        # a key that is a sibling's title holds that sibling's text (the export swaps two keys in Likutei Halakhot)
        if k is not None and k in text and (k == title or k not in sibling_titles):
            return text[k], k
    return None, None


def add_schema_node(parent: Node, snode: dict, he_t, en_t, ref: str, he_ref: str, commentary: bool, warnings,
                    is_root=False, default=False):
    nt = snode.get("nodeType")
    # the export types some containers JaggedArrayNode although they hold children and their text is keyed by title
    keyed = isinstance(he_t, dict) or isinstance(en_t, dict)
    if "nodes" in snode and (nt in (None, "SchemaNode") or keyed):
        if is_root or default:
            container = parent
        else:
            en, _ = node_titles(snode)
            container = Node(ref=ref, he_ref=he_ref, kind="schema", slug_part=sp.slugify(en))
        seen_refs, used_he, used_en = set(), set(), set()
        titles = frozenset(node_titles(c)[0] for c in snode["nodes"])
        for child in snode["nodes"]:
            cdef = bool(child.get("default"))
            if cdef:
                cref, che = container.ref, container.he_ref
            else:
                cen, che_t = node_titles(child)
                cref = f"{container.ref}, {cen}".strip()
                if cref in seen_refs:
                    # two sibling nodes with one title (Piskei HaSiddur has two "Arvit"): the text dict is keyed by
                    # title, so both would show the same text under the same ref. Keep the first.
                    warnings.append(f"{cref}: a second sibling node has the same title and was skipped")
                    continue
                seen_refs.add(cref)
                che = f"{container.he_ref}, {che_t}" if container.he_ref and che_t else (container.he_ref or che_t)
            hs, hk = _pick(he_t, child, titles)
            es, ek = _pick(en_t, child, titles)
            used_he.add(hk)
            used_en.add(ek)
            add_schema_node(container, child, hs, es, cref, che, commentary, warnings, default=cdef)
        for lang, t, used in (("Hebrew", he_t, used_he), ("English", en_t, used_en)):
            if isinstance(t, dict):
                lost = [k for k, v in t.items() if k not in used and _has_text(v)]
                if lost:
                    warnings.append(f"{ref}: {lang} text under keys matching no schema node was not generated: "
                                    f"{lost[:5]}")
        if container is not parent and container.kids:
            parent.kids.append(container)
    elif nt == "JaggedArrayNode":
        if is_root or default:
            target = parent
        else:
            en, _ = node_titles(snode)
            target = Node(ref=ref, he_ref=he_ref, kind="schema", slug_part=sp.slugify(en))
        attach_array(target, ref, he_ref, snode, he_t, en_t, commentary, warnings)
        if target is not parent and target.kids:
            parent.kids.append(target)
    else:
        if he_t or en_t:
            warnings.append(f"{ref}: node type {nt} not generated")


def build_tree(inp: Inputs) -> tuple:
    """(root, warnings) for the default layout (book > chapter > verse, tractate > amud > line, ...)."""
    warnings = []
    title = inp.title
    he_title = inp.schema.get("heTitle", "")
    root = Node(ref=title, he_ref=he_title, kind="root", slug_part=sp.slugify(title))
    commentary = inp.schema.get("dependence") == "Commentary"
    add_schema_node(root, inp.schema["schema"], inp.he, inp.en, title, he_title, commentary, warnings, is_root=True)
    lang = languages(inp.work)
    if lang:
        for node, _ in sp.walk(root):
            node.langs = (lang["main_lang"], lang["other_lang"] or "en")
    sp.finalize_tree(root)
    return root, warnings


_RANGE = re.compile(r"^(.*?) (\d+[ab])(?::(\d+))?(?:-(?:(\d+[ab])(?::(\d+))?|(\d+)))?$")


def _amud_index(s: str) -> int:
    return (int(s[:-1]) - 1) * 2 + (1 if s[-1] == "b" else 0)


def parse_range(whole_ref: str):
    """'T 2a:1-13a:15' -> ((amud_idx, line), (amud_idx, line)); open ends are 1 / a huge line."""
    m = _RANGE.match(whole_ref or "")
    if not m:
        return None
    _, a1, l1, a2, l2, only_line = m.groups()
    s = (_amud_index(a1), int(l1) if l1 else 1)
    if a2:
        e = (_amud_index(a2), int(l2) if l2 else 10 ** 9)
    elif only_line:
        e = (s[0], int(only_line))
    elif l1:
        e = s
    else:
        e = (s[0], 10 ** 9)
    return s, e


def build_perek_tree(inp: Inputs, root: Node, warnings: list):
    """By-perek tree over the same leaves, from the `Chapters` alt_struct of a Talmud-addressed array, or None."""
    schema = inp.schema
    snode = schema.get("schema", {})
    types = snode.get("addressTypes") or []
    alt = (schema.get("alts") or {}).get("Chapters")
    if snode.get("nodeType") != "JaggedArrayNode" or not types or types[0] != "Talmud" or not alt:
        return None
    groups = []
    for n in alt.get("nodes", []):
        rng = parse_range(n.get("wholeRef"))
        en, he = node_titles(n)
        if rng is None or not en:
            warnings.append(f"by-perek tree skipped: cannot read the range of {n.get('wholeRef')!r}")
            return None
        g = Node(ref=f"{en} ({n['wholeRef']})", he_ref=he, kind="perek", slug_part=sp.slugify(en))
        groups.append((rng[0], rng[1], g))
    if len(groups) < 2:
        return None
    if any(k.leaf for k in root.kids):
        warnings.append("by-perek tree skipped: text sits at amud level")
        return None
    perek_root = Node(ref=root.ref, he_ref=root.he_ref, kind="root", slug_part=root.slug_part)
    for amud in root.kids:
        a = _amud_index(amud.rel.split(":")[0])
        for child in amud.kids:
            line = int(child.rel.split(":")[1])
            for s, e, g in groups:
                if s <= (a, line) <= e:
                    g.kids.append(child)
                    break
            else:
                warnings.append(f"by-perek tree skipped: {child.ref} lies in no perek range")
                return None
    perek_root.kids = [g for _, _, g in groups if g.kids]
    sp.finalize_tree(perek_root)
    return perek_root


def add_amud_level(node: Node, amuds: dict):
    """In a by-perek tree that is a work's primary layout, put an amud node between a perek (or a line range of one)
    and its lines; `amuds` = {rel: amud node of the default tree}. A node that does not hold the whole amud (it is
    shared by two perakim, or cut by a line range) is named by its exact range, "Shabbat 20b:1-4". Leaves are the
    same objects, untouched. Idempotent."""
    if node.kind == "root":
        for k in node.kids:
            add_amud_level(k, amuds)
        return
    if node.kind not in ("perek", "range") or not node.kids or node.kids[0].kind == "amud":
        return
    kids = []
    for rel, group in itertools.groupby(node.kids, key=lambda k: k.rel.split(":")[0]):
        lines = list(group)
        whole = amuds[rel]
        ref, he_ref = whole.ref, whole.he_ref
        if len(lines) != len(whole.kids):
            first, last = lines[0], lines[-1]
            ref = f"{ref}:{first.rel.split(':')[1]}-{last.rel.split(':')[1]}"
            if he_ref:
                he_ref = f"{he_ref}:{first.he_rel.split(':')[1]}-{last.he_rel.split(':')[1]}"
        if ref == node.ref:          # a line range that lies inside one amud already is that amud's node
            kids.extend(lines)
            continue
        kids.append(Node(ref=ref, he_ref=he_ref, kind="amud", rel=rel, he_rel=whole.he_rel,
                         slug_part=whole.slug_part, kids=lines))
    node.kids = kids


# ---------------------------------------------------------------- rendering

def render(root: Node, he_version, en_version, source_sha256) -> tuple:
    """(md text, sidecar rows) of one scope; root is the level-1 heading."""
    lines, rows, order = [], [], []
    for node, level in sp.walk(root):
        row = {"ref": node.ref, "he_ref": node.he_ref, "level": level, "line_start": len(lines) + 1,
               "line_end": 0, "he_chars": node.he_chars, "en_chars": node.en_chars,
               "tok_est": int(node.tok), "leaf": node.leaf}
        if node.anchor:
            row["anchor"] = True
        if node.kind == "amud":
            row["amud"] = True
        row["he_version"], row["en_version"], row["source_sha256"] = he_version, en_version, source_sha256
        if node.he_fill:
            row["he_version"] = node.he_fill
        if node.en_fill:
            row["en_version"] = node.en_fill
        lines.append("#" * level + " " + node.ref.strip())
        lines.append("")
        if node.leaf:
            if node.he:
                lines.append(escape_body(node.he))
                lines.append("")
            if node.en:
                lines.append(escape_body(node.en))
                lines.append("")
        rows.append(row)
        order.append(level)
    total = len(lines)
    open_ = []          # stack of row indexes whose end is not yet known
    for i, lv in enumerate(order):
        while open_ and order[open_[-1]] >= lv:
            rows[open_.pop()]["line_end"] = rows[i]["line_start"] - 1
        open_.append(i)
    for i in open_:
        rows[i]["line_end"] = total
    return "".join(l + "\n" for l in lines), rows


def write_atomic(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- per work

_slug_owner = None


def work_slug(title: str, config_dir=None) -> str:
    """slugify(title); when two works of works.all.txt slugify alike, every one of them gets a title hash suffix."""
    global _slug_owner
    s = sp.slugify(title)
    if _slug_owner is None:
        from corpus import select as sel
        counts = {}
        try:
            for t, _ in sel.read_list("all", config_dir or sel.CONFIG):
                counts[sp.slugify(t)] = counts.get(sp.slugify(t), 0) + 1
        except OSError:
            counts = {}
        _slug_owner = {k for k, v in counts.items() if v > 1}
    if s in _slug_owner:
        s += "-" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:6]
    return s


def plan_work(work, snapshot=DEFAULT_DEST, manifest=None, inp=None) -> dict:
    inp = inp or load_inputs(work, snapshot, manifest)
    root, warnings = build_tree(inp)
    slug = work_slug(inp.title)
    leaves = sum(1 for n, _ in sp.walk(root) if n.leaf)
    stub = leaves == 0
    perek_root = None if stub else build_perek_tree(inp, root, warnings)
    scopes = sp.plan(root, slug, perek_root)
    if perek_root is not None and all(sc.layout == "by-perek" for sc in scopes):
        # planned first, grouped after: the scopes and their slugs are those of the tree without amud nodes, and
        # the node and outline caps do not count the grouping level (corpus/validate.py counts the same way)
        amuds = {a.rel: a for a in root.kids}
        for node in [sc.node for sc in scopes] + [perek_root]:
            add_amud_level(node, amuds)
            sp.finalize_tree(node)
        for sc in scopes:
            if sc.node.depth > sp.MAX_DEPTH and "depth" not in sc.over:
                sc.over.append("depth")
    return {"inp": inp, "slug": slug, "root": root, "perek_root": perek_root, "scopes": scopes,
            "warnings": warnings, "stub": stub, "leaves": leaves}


def scope_record(sc, files=True) -> dict:
    node = sc.node
    best = None
    for n, _ in sp.walk(node):
        if n.leaf and (best is None or n.he_chars + n.en_chars > best.he_chars + best.en_chars):
            best = n
    rec = {"slug": sc.slug, "title": node.ref, "file": sc.slug + ".md", "sidecar": sc.slug + ".sidecar.jsonl",
           "layout": sc.layout, "parent": sc.parent, "range": sc.range, "nodes": node.n, "depth": node.depth,
           "outline_tokens": sp.outline_tokens(node), "he_chars": node.he_chars, "en_chars": node.en_chars,
           "over_cap": sc.over}
    if best is not None:
        rec["max_leaf"] = {"ref": best.ref, "he_chars": best.he_chars, "en_chars": best.en_chars,
                           "est_tokens": int(round(best.tok))}
    return rec


def read_scopes_json(out_dir, slug):
    p = Path(out_dir) / f"{slug}.scopes.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def is_current(work, out_dir=DEFAULT_OUT, snapshot=DEFAULT_DEST, manifest=None) -> bool:
    """Resumable: scopes.json present, same generator version and source hash, every md newer than the inputs."""
    manifest = manifest if manifest is not None else load_manifest(snapshot)
    paths = input_paths(work, snapshot)
    fills_cfg = fl.load_fills()
    sha = source_hash(input_shas(work, snapshot, manifest, fills_cfg),
                      fills_cfg["works"].get(work["title"], {}))
    rec = read_scopes_json(out_dir, work_slug(work["title"]))
    if not rec or rec.get("gen_version") != GEN_VERSION or rec.get("source_sha256") != sha:
        return False
    if any(rec.get(k) != languages(work).get(k) for k in ("main_lang", "other_lang")):
        return False
    newest = max((input_file(snapshot, p).stat().st_mtime for p in paths.values()
                  if p and input_file(snapshot, p).exists()), default=0)
    for s in rec["scopes"]:
        for name in (s["file"], s["sidecar"]):
            f = Path(out_dir) / name
            if not f.exists() or f.stat().st_mtime < newest:
                return False
    return True


def _is_alt(rec: dict) -> bool:
    """An alt-struct scope record (layout `by-<alt>`, e.g. by-parasha); by-perek is a planned layout, not an alt."""
    lay = rec.get("layout", "")
    return lay.startswith("by-") and lay != "by-perek"


def write_work(res: dict, out_dir=DEFAULT_OUT) -> dict:
    """Write every leaf scope of a planned work (md + sidecar + <slug>.scopes.json); returns the scopes.json dict."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    inp, slug = res["inp"], res["slug"]
    old = read_scopes_json(out_dir, slug)
    kept_alt = []
    if old:
        for s in old["scopes"]:
            if _is_alt(s):   # alt-struct scopes (spi gen --alt) survive a regeneration of the work
                kept_alt.append(s)
                continue
            for name in (s["file"], s["sidecar"]):
                (out_dir / name).unlink(missing_ok=True)
    records = []
    for sc in res["scopes"]:
        md, rows = render(sc.node, inp.he_version, inp.en_version, inp.source_sha256)
        write_atomic(out_dir / (sc.slug + ".md"), md)
        write_atomic(out_dir / (sc.slug + ".sidecar.jsonl"),
                     "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        records.append(scope_record(sc))
        if val.sidecar_outline_tokens(rows) != records[-1]["outline_tokens"]:
            res["warnings"].append(f"{sc.slug}: sidecar outline {val.sidecar_outline_tokens(rows)} != planned "
                                   f"{records[-1]['outline_tokens']} tokens")
    records.extend(kept_alt)
    root = res["root"]
    best = max((r["max_leaf"] for r in records if "max_leaf" in r),
               key=lambda m: m["he_chars"] + m["en_chars"], default=None)
    data = {
        "work": inp.title, "slug": slug, "stub": res["stub"], "gen_version": GEN_VERSION,
        "source_sha256": inp.source_sha256, "sources": input_paths(inp.work) | {"sha256": inp.shas},
        "he_version": inp.he_version, "en_version": inp.en_version,
        **{k: v for k, v in languages(inp.work).items() if v},
        **({"fills": inp.fills} if inp.fills else {}),
        "unsplit": {"nodes": root.n, "depth": root.depth, "outline_tokens": sp.outline_tokens(root),
                    "by_perek_nodes": res["perek_root"].n if res["perek_root"] else None},
        "caps": {"depth": sp.MAX_DEPTH, "nodes": sp.MAX_NODES, "outline_tokens": sp.MAX_OUTLINE_TOKENS},
        "max_leaf": best, "scopes": records, "warnings": res["warnings"],
    }
    write_atomic(out_dir / f"{slug}.scopes.json", json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return data


def generate_work(work, out_dir=DEFAULT_OUT, snapshot=DEFAULT_DEST, manifest=None, force=False) -> dict:
    """Generate (or skip when current) one work. Returns {'status': 'generated'|'skipped', ...}."""
    manifest = manifest if manifest is not None else load_manifest(snapshot)
    if not force and is_current(work, out_dir, snapshot, manifest):
        return {"status": "skipped", "title": work["title"]}
    res = plan_work(work, snapshot, manifest)
    data = write_work(res, out_dir)
    out = {"status": "generated", "title": work["title"], "scopes": len(data["scopes"]), "stub": data["stub"],
           "nodes": data["unsplit"]["nodes"], "warnings": len(data["warnings"])}
    del res
    gc.collect()
    return out


def passage_report(out_dir=DEFAULT_OUT, top=20) -> list:
    """Largest passages over the generated scopes, in exact o200k tokens (Hebrew + English body of one leaf).
    Candidates are the largest leaf of every scope by characters (recorded at generation); the top `top` by
    estimated tokens are re-read from the markdown and counted exactly."""
    cands = []
    for p in sorted(Path(out_dir).glob("*.scopes.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        for s in data["scopes"]:
            m = s.get("max_leaf")
            if m:
                cands.append((m["est_tokens"], m["ref"], s["file"], s["sidecar"]))
    cands.sort(reverse=True)
    out = []
    for est, ref, md, sidecar in cands[:top]:
        row = None
        with open(Path(out_dir) / sidecar, encoding="utf-8") as f:
            for line in f:
                if f'"ref": {json.dumps(ref, ensure_ascii=False)},' in line:
                    r = json.loads(line)
                    if r["ref"] == ref and r["leaf"]:
                        row = r
                        break
        if not row:
            continue
        body = (Path(out_dir) / md).read_text(encoding="utf-8").split("\n")[row["line_start"]:row["line_end"]]
        out.append((sp.count_tokens("\n".join(l for l in body if l)), ref, md))
    out.sort(reverse=True)
    return out


# ---------------------------------------------------------------- thin ref-only tree from an alt_struct

_VERSE = re.compile(r"^(.*) (\d+):(\d+)$")


def _verse_key(ref: str):
    m = _VERSE.match(ref)
    return (int(m.group(2)), int(m.group(3))) if m else None


def _expand_range(rng: str, work_title: str, leaves: list) -> list:
    """'Genesis 1:1-2:3' / 'Genesis 4:19-22' -> the leaf refs (chapter:verse) of the work between the ends."""
    base = rng[len(work_title):].strip() if rng.startswith(work_title) else rng
    a, _, b = base.partition("-")
    ka = tuple(int(x) for x in a.split(":"))
    kb = tuple(int(x) for x in b.split(":")) if b else ka
    if len(ka) != 2 or len(kb) not in (1, 2):
        raise ValueError(f"cannot read the range {rng!r}")
    if len(kb) == 1:
        kb = (ka[0], kb[0])
    return [r for r, k in leaves if ka <= k <= kb]


def build_alt_ref_tree(inp: Inputs, root: Node, alt_name: str, node_label: str, leaf_label: str) -> Node:
    """Thin, ref-only tree from a schema alt_struct whose children are ArrayMapNodes with `refs`:
    `# <Work> (by <alt_name>)` > `## <node_label> <title> (<wholeRef>)` > `### <leaf_label> N (<ref>)`, each leaf body
    listing the verse refs of its range (no text). Verse refs come from the leaves of `root` (chapter:verse refs).
    Reusable for any work with such an alt_struct (Parasha on the Torah books)."""
    alt = (inp.schema.get("alts") or {}).get(alt_name)
    if not alt or not alt.get("nodes"):
        raise ValueError(f"{inp.title}: no alt_struct {alt_name!r}")
    leaves = [(n.ref, _verse_key(n.ref)) for n, _ in sp.walk(root) if n.leaf and _verse_key(n.ref)]
    top = Node(ref=f"{inp.title} (by {alt_name})", he_ref=inp.schema.get("heTitle", ""), kind="root",
               slug_part=sp.slugify(inp.title))
    for an in alt["nodes"]:
        en, he = node_titles(an)
        sec = Node(ref=f"{node_label} {en} ({an['wholeRef']})", he_ref=he, kind="seq",
                   slug_part=sp.slugify(en))
        for i, rng in enumerate(an.get("refs") or [], 1):
            verses = _expand_range(rng, inp.title, leaves)
            if not verses:
                raise ValueError(f"{rng}: no verse of {inp.title} inside the range")
            leaf = Node(ref=f"{leaf_label} {i} ({rng})", kind="seq", leaf=True, slug_part=str(i))
            leaf.en = ", ".join(verses)
            sec.kids.append(leaf)
        if not sec.kids:
            raise ValueError(f"{an['wholeRef']}: alt_struct node has no refs")
        top.kids.append(sec)
    return sp.finalize_tree(top)


def register_alt_scope(out_dir, work_slug_, record: dict):
    """Add (or replace) an alt-struct scope in its work's scopes.json so validate and build-trees cover it."""
    data = read_scopes_json(out_dir, work_slug_)
    if data is None:
        return False   # the work has not been generated into this folder: nothing to register in
    data["scopes"] = [s for s in data["scopes"] if s["slug"] != record["slug"]] + [record]
    write_atomic(Path(out_dir) / f"{work_slug_}.scopes.json", json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return True


def generate_alt_ref_tree(work, alt_name="Parasha", node_label="Parashat", leaf_label="Aliyah",
                          out_dir=DEFAULT_OUT, snapshot=DEFAULT_DEST, manifest=None) -> dict:
    """Write `<slug>-by-<alt>.md` + sidecar (the sidecar rows carry the work's text version and source hash)."""
    inp = load_inputs(work, snapshot, manifest)
    root, _ = build_tree(inp)
    top = build_alt_ref_tree(inp, root, alt_name, node_label, leaf_label)
    slug = f"{work_slug(inp.title)}-by-{sp.slugify(alt_name)}"
    md, rows = render(top, inp.he_version, inp.en_version, inp.source_sha256)
    out_dir = Path(out_dir)
    write_atomic(out_dir / f"{slug}.md", md)
    write_atomic(out_dir / f"{slug}.sidecar.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    register_alt_scope(out_dir, work_slug(inp.title), {
        "slug": slug, "title": top.ref, "file": slug + ".md", "sidecar": slug + ".sidecar.jsonl",
        "layout": f"by-{sp.slugify(alt_name)}", "parent": "", "range": False, "nodes": top.n, "depth": top.depth,
        "outline_tokens": sp.outline_tokens(top), "he_chars": top.he_chars, "en_chars": top.en_chars,
        "over_cap": sp.breaches(top)})
    return {"slug": slug, "nodes": top.n, "depth": top.depth, "sections": len(top.kids),
            "leaves": sum(len(k.kids) for k in top.kids), "path": out_dir / f"{slug}.md"}
