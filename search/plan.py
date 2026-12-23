"""reading_plan: the ranges that cover one whole work once, in order, a group for each reader.

Every ref is checked the way get_content will read it (resolve, then the lines of its first and last passage), so a
plan never names a range that reads something else.
"""
import collections
import math
import threading
from dataclasses import dataclass, field

from search.library import NotFound, position, tokens
from search.refs import join_range

# Estimated tokens of one reader's ranges. Measured on recorded Haiku 5.5 readers: 0.65-0.8 of its tokens per
# character of get_content answers, mostly Hebrew (0.5-0.65 mostly English), so 40,000 estimated is at most about
# 80,000 Haiku tokens of text, and the reader stays under the 100,000 where the price of a request goes up fivefold.
CAP = 40_000
MAX_READERS = 8
MAX_REFS = 40          # of one reader: each is a call of its own
_CACHE = 64


@dataclass(eq=False)
class Node:
    scope: str
    ref: str
    first_line: int
    last_line: int
    size: int = 0          # estimated tokens of its text and headings, as get_content returns them
    heads: int = 0         # of the headings alone
    kids: list = field(default_factory=list)

    def leaf(self, end: int = 0) -> "Node":
        """The first (end=0) or last (end=-1) passage under this node."""
        return self.kids[end].leaf(end) if self.kids else self


def _trees(lib, scope: str) -> list:
    rows = lib.rows(scope)
    if not rows.rows:
        return []
    lines = lib.lines(scope, 1, max(r["line_end"] for r in rows.rows))

    def node(i):
        row = rows.rows[i]
        out = Node(scope, row["ref"], row["line_start"], row["line_end"])
        out.kids = [node(k) for k in rows.children[i]]
        # the passages as the cards count them (the sidecar), plus the headings, which the cards leave out
        own = lines[out.first_line - 1:out.kids[0].first_line - 1 if out.kids else out.last_line]
        out.heads = tokens("\n".join(x for x in own if x.startswith("#"))) + sum(k.heads for k in out.kids)
        text = row["tok_est"] or tokens("\n".join(x for x in lines[out.first_line - 1:out.last_line]
                                                  if not x.startswith("#")))
        out.size = text + out.heads
        return out

    return [node(i) for i, parent in enumerate(rows.parent) if parent is None]


def _chapter(node: Node) -> bool:
    """A numbered first level (a chapter, a daf, a siman), or a section that holds nothing but passages."""
    at = position(node.ref)
    return bool(at and len(at[1]) == 1) or not any(k.kids for k in node.kids)


def _units(node: Node) -> list:
    """The pieces that are not cut: chapters, and what is inside a chapter only when it is over the cap."""
    if not node.kids or (node.size <= CAP and _chapter(node)):
        return [node]
    return [u for k in node.kids for u in _units(k)]


def _cut(node: Node, over: int) -> list:
    return [u for k in node.kids for u in _cut(k, over)] if node.kids and node.size > over else [node]


def _pack(units: list, capacity: int) -> list:
    groups, size = [], 0
    for u in units:
        if not groups or size + u.size > capacity:
            groups.append([])
            size = 0
        groups[-1].append(u)
        size += u.size
    return groups


def _even(units: list, n: int) -> list:
    """At most `n` consecutive groups whose largest is as small as it can be."""
    low, high = max(u.size for u in units), sum(u.size for u in units)
    while low < high:
        mid = (low + high) // 2
        if len(_pack(units, mid)) <= n:
            high = mid
        else:
            low = mid + 1
    return _pack(units, low)


def _groups(units: list, fewest: int = 1) -> list:
    """As few groups under the cap as hold the work. When eight are not enough, chapters are cut inside."""
    fewest = max(fewest, math.ceil(sum(u.size for u in units) / CAP))
    for over in (None, CAP // 4, 0):
        if over is not None:
            units = [piece for u in units for piece in _cut(u, over)]
        for n in range(fewest, MAX_READERS + 1):
            groups = _even(units, n)
            if max(sum(u.size for u in g) for g in groups) <= CAP:
                return groups
    # a single passage over the cap goes alone, and the others stay under it when eight readers allow
    groups = _pack(units, CAP)
    return groups if len(groups) <= MAX_READERS else _even(units, MAX_READERS)


def _cover(node: Node, chosen: set) -> list:
    """The highest nodes that hold exactly the chosen units."""
    if node in chosen:
        return [node]
    out = [c for k in node.kids for c in _cover(k, chosen)]
    return [node] if node.kids and out == node.kids else out


def _candidates(first: Node, last: Node):
    """Ways to write one ref from the start of `first` to the end of `last`."""
    if first is last:
        yield first.ref
        return
    ends = {(first.ref, last.ref): None, (first.leaf().ref, last.leaf(-1).ref): None}          # once when they are leaves
    for a, b in ends:
        x, y = position(a), position(b)
        if x and y and x[0] == y[0] and len(x[1]) == len(y[1]):
            yield join_range(a, b)


def _parts(lib, refs, ref: str, first: Node, last: Node):
    """The parts get_content answers for `ref`, or None when it does not read exactly `first` to `last`."""
    answer = refs.resolve(ref, near=False)
    if answer.get("not_found") or answer["type"] == "work":
        return None
    try:
        a, i = lib._place(answer["start"])
        b, j = lib._place(answer["end"] or answer["start"])
        if (a, lib.rows(a).rows[i]["line_start"]) != (first.scope, first.first_line):
            return None
        if (b, lib.rows(b).rows[j]["line_end"]) != (last.scope, last.last_line):
            return None
        return lib.content(answer["start"], answer["end"]).get("parts", 1)
    except NotFound:
        return None


def _ends(first: int, last: int):
    """Where to try to end a range that starts at `first`: the last eight places, then half the way each time, so
    that a work whose ranges do not resolve costs a few tries for each start and not one for each pair."""
    for j in range(last, max(first, last - 8), -1):
        yield j
    j = max(first, last - 8)
    while j > first:
        yield j
        j = (first + j) // 2
    yield first


def _write(lib, refs, nodes: list) -> tuple:
    """([{ref, parts}], refs that no get_content call reads) for consecutive nodes, in as few refs as resolve."""
    out, missing, nodes, i = [], [], list(nodes), 0
    while i < len(nodes):
        found = None
        for j in _ends(i, len(nodes) - 1):
            for ref in _candidates(nodes[i], nodes[j]):
                parts = _parts(lib, refs, ref, nodes[i], nodes[j])
                if parts:
                    found = (j, {"ref": ref, "parts": parts})
                    break
            if found:
                break
        if found:
            out.append(found[1])
            i = found[0] + 1
        elif nodes[i].kids:
            nodes[i:i + 1] = nodes[i].kids
        else:
            missing.append(nodes[i].ref)
            i += 1
    return out, missing


class Planner:
    def __init__(self, library, refs):
        self.lib, self.refs = library, refs
        self.cache = collections.OrderedDict()          # slug -> (stamp, plan)
        self.lock = threading.Lock()

    def plan(self, slug: str) -> dict:
        card = self.lib.cards.works[slug]
        out = {"work": slug, "title": card["en_title"], "he_title": card.get("he_title", "")}
        limit = CAP * MAX_READERS
        if card.get("tokens", 0) > limit:
            return self._too_large(out, card["tokens"], limit)
        scopes = self.lib.cards.primary(slug)
        stamp = (CAP, MAX_READERS, *(self.lib._page_stamp(s) for s in scopes))
        with self.lock:                        # one plan at a time: simultaneous calls for a work wait for its first
            hit = self.cache.get(slug)
            if not hit or hit[0] != stamp:
                hit = self.cache[slug] = (stamp, self._plan(out, scopes, limit))
            self.cache.move_to_end(slug)
            while len(self.cache) > _CACHE:
                self.cache.popitem(last=False)
            return hit[1]

    @staticmethod
    def _too_large(out: dict, size: int, limit: int) -> dict:
        return dict(out, tokens=size, whole=False,
                    note=f"Too large to read whole (at most {MAX_READERS} ranges of {CAP} tokens, {limit} together): "
                         "search it in the ordinary way, and say in the answer which parts of the work were not "
                         "covered.")

    def _plan(self, out: dict, scopes: list, limit: int) -> dict:
        roots = [r for s in scopes for r in _trees(self.lib, s)]
        size = sum(r.size for r in roots)
        if size > limit or not roots:
            return self._too_large(out, size, limit)
        units, count = [u for r in roots for u in _units(r)], 1
        while True:
            groups = _groups(units, count)
            if max(sum(u.size for u in g) for g in groups) > CAP * 11 // 10:      # long passages: no even division
                return self._too_large(out, size, limit)
            readers, missing, most = [], [], 0
            for group in groups:
                chosen = set(group)
                refs, lost = _write(self.lib, self.refs, [n for r in roots for n in _cover(r, chosen)])
                missing += lost
                most = max(most, len(refs))
                if refs:
                    entry = refs[0] if len(refs) == 1 else {"refs": refs}
                    readers.append(dict(entry, tokens=sum(u.size for u in group)))
            if most <= MAX_REFS:
                break
            count = max(count + 1, len(groups) + 1, math.ceil(sum(len(r.get("refs") or [r]) for r in readers) / MAX_REFS))
            if count > MAX_READERS:
                return dict(out, tokens=size, whole=False, note="Made of too many separate pieces to read whole: "
                            "search it in the ordinary way, and say in the answer that the work was not read whole.")
        out.update(tokens=size, whole=True, readers=readers)
        if missing:
            out.update(not_covered=missing,
                       note="get_content cannot read the refs in not_covered: say so in the answer.")
        return out
