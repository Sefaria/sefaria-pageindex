"""The one tool registry that the HTTP service and the MCP server share. Every tool is read-only."""
import json
from dataclasses import dataclass

from index import keyword as kw
from index import links
from search import author
from search import brief as brief_mod
from search.library import Browser, Library, NotFound, Structure
from search.plan import Planner
from search.refs import Refs, key
from search.route import MAX_SCOPES, Router

BOTH = ("stdio", "http")
MAX_HITS = 30
LINKS_PAGE = 40
LINKS_FETCH = 3000


class BadRequest(ValueError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple
    run: str                              # the Service method
    transports: tuple = BOTH
    aliases: tuple = ()                   # (short name, parameter), for query strings

    @property
    def schema(self) -> dict:
        return {"type": "object", "properties": self.properties, "required": list(self.required),
                "additionalProperties": False}


def _s(text):
    return {"type": "string", "description": text}


def _i(text, default):
    return {"type": "integer", "minimum": 1, "description": text, "default": default}


def _list(text):
    return {"type": "array", "items": {"type": "string"}, "description": text}


TOOLS = (
    Tool("brief", "Start here: refs named in the question, best passages, linked commentaries, up to 8 candidate "
         "scopes and passages to read.",
         {"question": _s("The user's question"), "queries": _list("Other wordings, in Hebrew, Aramaic or English")},
         ("question",), "brief", aliases=(("q", "question"),)),
    Tool("resolve_ref", "Turn a title, ref, range, daf or parasha (Hebrew or English) into a real Sefaria ref. A "
         "missing ref answers not_found with the nearest real refs.",
         {"query": _s("For example 'Berakhot 2a:3', 'ברכות ב.', 'Rashi on Genesis 1:1'")},
         ("query",), "resolve_ref", aliases=(("q", "query"), ("ref", "query"))),
    Tool("search_text", "Keyword (BM25) search over every passage, section and card of the library. No vectors. "
         "Hebrew words are matched with their attached prefixes and common spellings. The answer has total and more: "
         f"ask for the next page while more is true. Only the best {kw.CANDIDATES} matches are ranked, so total stops "
         "there.",
         {"query": _s("Words to find, Hebrew or English"), "limit": _i("At most 30", 10),
          "scope": _s("Only this scope"), "work": _s("Only this work (slug, English or Hebrew title)"),
          "category": _s("Only this category path, for example 'Talmud/Bavli'"),
          "kind": {"type": "string", "enum": ["leaf", "node", "card"]},
          "page": _i("Page number; a page holds `limit` hits", 1)},
         ("query",), "search_text", aliases=(("q", "query"),)),
    Tool("route", "Find where to look. Give 3 to 6 queries in Hebrew, Aramaic and English; get up to 30 candidate "
         "scopes, each with its matching sentence. Open at most 8 of them.",
         {"queries": _list("The wordings of one question"), "limit": _i("At most 30", MAX_SCOPES)},
         ("queries",), "route", aliases=(("q", "queries"),)),
    Tool("list_scopes", "Browse the library, a page at a time: categories, then works, then the scopes of a work.",
         {"category": _s("Category path, for example 'Halakhah/Mishneh Torah'; empty for the top"),
          "corpus": _s("Only this corpus, for example 'Bavli Seder Zeraim'"),
          "work": _s("A work (slug or English title): lists its scopes"), "page": _i("Page number", 1)},
         (), "list_scopes"),
    Tool("get_structure", "One level of a scope's tree, at most 60 children a page (fewer when they are long), matches of the query first. "
         "Each child has its ref, he_ref and a label marked summary, note, snippet or text.",
         {"scope": _s("A scope slug from route, search_text or list_scopes"),
          "node": _s("A ref inside the scope; empty for the top"), "query": _s("Put matching children first"),
          "page": _i("Page number", 1)},
         ("scope",), "get_structure", aliases=(("q", "query"),)),
    Tool("get_content", "The whole passage of a ref or range, Hebrew and English. A passage over 8,000 tokens comes "
         "in numbered parts.",
         {"ref": _s("A ref or range"), "part": _i("Part number of a long passage", 1)},
         ("ref",), "get_content", aliases=(("q", "ref"),)),
    Tool("reading_plan", "For a question about one whole work: the ranges that cover all of it once, in order, one "
         "entry for each reader, with the parts get_content answers for each ref. A work too large to read whole "
         "answers whole: false.",
         {"work": _s("Slug, English or Hebrew title")}, ("work",), "reading_plan", aliases=(("q", "work"),)),
    Tool("other_works", "The best passages in the author's other works, for a question about one work: at most 12, "
         "spread over the author's books. Only the first 6 queries are used. A hit only shares words with the query: read it before you use it.",
         {"work": _s("Slug, English or Hebrew title of the work the question is about"),
          "queries": _list("2 to 4 wordings of the subject alone, in Hebrew and English, without the work's title")},
         ("work", "queries"), "other_works", aliases=(("q", "queries"), ("query", "queries"))),
    Tool("get_links", "Commentaries, parallels and other links of a ref, a page at a time.",
         {"ref": _s("A ref or range"), "type": _s("Only this link type, for example 'commentary'"),
          "category": _s("Only this category of the other side, for example 'Halakhah'"),
          "page": _i("Page number", 1)},
         ("ref",), "get_links", aliases=(("q", "ref"),)),
)
BY_NAME = {t.name: t for t in TOOLS}


def offered(transport: str) -> list:
    return [t for t in TOOLS if transport in t.transports]


def _coerce(tool: Tool, args: dict) -> dict:
    aliases = dict(tool.aliases)
    out = {}
    for name, value in (args or {}).items():
        name = name if name in tool.properties else aliases.get(name, name)
        spec = tool.properties.get(name)
        if spec is None:
            raise BadRequest(f"{tool.name} takes {', '.join(tool.properties) or 'nothing'}; not {name!r}")
        if value is None or value == "":
            continue
        if spec["type"] == "array":
            value = value if isinstance(value, list) else [value]
            if not all(isinstance(v, str) for v in value):
                raise BadRequest(f"{name} must be a list of strings")
            out[name] = out.get(name, []) + value
            continue
        if isinstance(value, list):
            value = value[-1]
        if spec["type"] == "integer":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise BadRequest(f"{name} must be a whole number") from None
            if value < 1:
                raise BadRequest(f"{name} starts at 1")
        elif not isinstance(value, str):
            raise BadRequest(f"{name} must be a string")
        elif "enum" in spec and value not in spec["enum"]:
            raise BadRequest(f"{name} must be one of {', '.join(spec['enum'])}")
        out[name] = value
    missing = [r for r in tool.required if r not in out]
    if missing:
        raise BadRequest(f"{tool.name} needs {', '.join(missing)}")
    return out


class Service:
    def __init__(self, data_dir=None, build_dir=None, snapshot=None, report=lambda m: None):
        self.lib = Library(data_dir, build_dir)
        self.lib.searcher                                    # fail at start, not on the first question
        self.refs = Refs(self.lib, snapshot=snapshot, report=report)
        self.router = Router(self.lib, self.refs)
        self.structure = Structure(self.lib)
        self.browser = Browser(self.lib)
        self.planner = Planner(self.lib, self.refs)

    def call(self, name: str, args: dict = None) -> dict:
        tool = BY_NAME.get(name)
        if tool is None:
            raise BadRequest(f"no tool {name!r}")
        args = _coerce(tool, args)
        try:
            return getattr(self, tool.run)(**args)
        except NotFound as e:
            return {"not_found": True, "error": str(e)}

    def _work(self, value: str) -> str:
        """The slug of a work named by slug or title. The index filter takes slugs only: a title handed to it may
        match nothing, or drop the filter."""
        cards = self.lib.cards
        if value in cards.works:
            return value
        if value in cards.by_title:
            return cards.by_title[value]
        for ref, _, _, rank in self.refs.titles(key(value)):
            if rank <= 1 and ref in cards.by_title:
                return cards.by_title[ref]
        near = ", ".join(f"{n['ref']} ({n['work']})" for n in self.refs.suggest(value))
        raise NotFound(f"no work {value!r}" + (f"; nearest: {near}" if near else ""))

    # ------------------------------------------------------------ tools

    def brief(self, question, queries=None):
        return brief_mod.brief(self.lib, self.refs, self.router, question, queries)

    def resolve_ref(self, query):
        return self.refs.resolve(query)

    def route(self, queries, limit=MAX_SCOPES):
        return self.router.route(queries, limit)

    def search_text(self, query, limit=10, scope="", work="", category="", kind="", page=1):
        if scope:
            self.lib.scope_card(scope)
        work = self._work(work) if work else None
        size = min(limit, MAX_HITS)
        hits, total, capped = self.lib.searcher.page(query, size, page, scope=scope or None, work=work,
                                             category=category.strip("/") or None, kind=kind or None)
        pages = max(1, -(-total // size))
        if page > pages:
            why = f"; only the best {total} matches are ranked" if capped else ""
            raise NotFound(f"page {page} of {pages} does not exist{why}")
        keep = ("ref", "he_ref", "scope", "title", "category", "kind", "score")
        out = {"query": query, "page": page, "total": total, "more": page < pages,
               "hits": [dict({k: h[k] for k in keep}, sentence=h["snippet"]) for h in hits]}
        if capped:
            out["note"] = f"Only the {total} best matches are ranked; narrow with scope, work or category."
        return out

    def list_scopes(self, category="", corpus="", work="", page=1):
        return self.browser.list(category, corpus, self._work(work) if work else "", page)

    def get_structure(self, scope, node="", query="", page=1):
        rows = self.lib.rows(scope)                          # refuses an unknown slug
        if node and node not in rows.by_ref:
            answer = self.refs.resolve(node)
            node = answer["ref"] if not answer.get("not_found") else node
        return self.structure.get(scope, node, query, page)

    def get_content(self, ref, part=1):
        answer = self.refs.resolve(ref)
        if answer.get("not_found"):
            return answer
        if answer["type"] == "work":
            return dict(answer, note="This work is split into scopes: browse one with get_structure.")
        out = self.lib.content(answer["start"], answer["end"], part)
        if "cut_from" in answer:
            cut = f"Cut to the passages this work has inside {answer['cut_from']}."
            out["note"] = f"{cut} {out['note']}" if "note" in out else cut
        return dict(out, ref=answer["ref"], he_ref=answer["he_ref"])

    def reading_plan(self, work):
        return self.planner.plan(self._work(work))

    def other_works(self, work, queries):
        return author.other_works(self.lib, self._work(work), queries)

    def get_links(self, ref, type="", category="", page=1):
        answer = self.refs.resolve(ref)
        if answer.get("not_found"):
            return answer
        name = answer["ref"]
        if links.parse_ref(name) is None and name in self.lib.cards.by_title:
            raise BadRequest("name a chapter, daf or passage: a whole work has too many links")
        rows = links.lookup(name, db_path=self.lib.build / "links.sqlite", type=type or None,
                            category=category or None, limit=LINKS_FETCH)
        counts = {}
        for r in rows:
            counts[r["category"]] = counts.get(r["category"], 0) + 1
        pages = max(1, -(-len(rows) // LINKS_PAGE))
        if page > pages:
            raise NotFound(f"page {page} of {pages} does not exist")
        items = [{"ref": r["ref"], "type": r["type"], "category": r["category"], "work": r["text"],
                  "on": r["matched"]} for r in rows[(page - 1) * LINKS_PAGE:page * LINKS_PAGE]]
        out = {"ref": name, "total": len(rows), "page": page, "pages": pages, "categories": counts, "links": items}
        if len(rows) == LINKS_FETCH:
            out["note"] = f"Only the first {LINKS_FETCH} links are listed: filter by type or category."
        return out


def dumps(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
