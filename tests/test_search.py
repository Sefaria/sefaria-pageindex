"""The search service over a small library built in a tmp folder: three works, their index, links and schemas."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from index import keyword as kw
from index import links
from search import library, registry
from search.app import create_app
from search.refs import gematria, key, parse_address

REPO = Path(__file__).resolve().parents[1]


def write_scope(scopes: Path, slug: str, title: str, tree: list, notes=None):
    """Write `<slug>.md`, its sidecar and its tree from [(ref, he_ref, [children] or text)]."""
    md, rows, structure = [], [], []

    def add(ref, he_ref, body, level, out):
        start = len(md) + 1
        md.extend(["#" * level + " " + ref, ""])
        leaf = isinstance(body, str)
        row = {"ref": ref, "he_ref": he_ref, "level": level, "line_start": start, "line_end": 0, "leaf": leaf}
        rows.append(row)
        node = {"title": ref, "ref": ref}
        if notes and ref in notes:
            node["summary"] = notes[ref]
        out.append(node)
        if leaf:
            md.extend(body.split("\n") + [""])
        else:
            node["nodes"] = []
            for child in body:
                add(*child, level + 1, node["nodes"])
        row["line_end"] = len(md)

    add(title, "", tree, 1, structure)
    (scopes / f"{slug}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (scopes / f"{slug}.sidecar.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (scopes / f"{slug}.tree.json").write_text(json.dumps({"structure": structure}, ensure_ascii=False),
                                              encoding="utf-8")


def card(level, slug, title, he, category, **extra):
    id_ = f"work:{slug}" if level == "work" else f"scope:{slug}"
    return dict({"id": id_, "level": level, "slug": slug, "en_title": title, "he_title": he,
                 "category_path": category, "author": "", "description": ""}, **extra)


COMMENTS = "tosafot-on-tractate"          # a commentary with nothing on 2a:1, 2a:5 or 2b:9


LONG = "\n\n".join(f"Paragraph {i} speaks of the oven and the sages who disputed it at great length indeed." * 40
                   for i in range(60))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("search")
    data, build, snap = root / "data", root / "build", root / "snapshot"
    scopes = data / "scopes"
    for d in (scopes, build, snap / "schemas", snap / "links"):
        d.mkdir(parents=True)
    gen = [("Genesis 1", "בראשית א׳", [
        ("Genesis 1:1", "בראשית א׳:א׳", "בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִים\n\nWhen God began to create heaven and earth"),
        ("Genesis 1:2", "בראשית א׳:ב׳", "והארץ היתה תהו ובהו\n\nThe earth being unformed and void"),
        ("Genesis 1:3", "בראשית א׳:ג׳", "ויאמר אלהים יהי אור\n\nGod said, Let there be light; and there was light")]),
        ("Genesis 2", "בראשית ב׳", [
            ("Genesis 2:1", "בראשית ב׳:א׳", "ויכלו השמים והארץ\n\nThe heaven and the earth were finished")])]
    write_scope(scopes, "genesis", "Genesis", gen, notes={"Genesis 2": "The seventh day and rest"})
    write_scope(scopes, "rashi-on-genesis", "Rashi on Genesis", [("Rashi on Genesis 1", "רש\"י על בראשית א׳", [
        ("Rashi on Genesis 1:1", "רש\"י על בראשית א׳:א׳", [
            ("Rashi on Genesis 1:1:1", "רש\"י על בראשית א׳:א׳:א׳",
             "בראשית אמר רבי יצחק\n\nIn the beginning, said Rabbi Isaac, about the creation")])])])
    # a tractate split by perek: it has no node for a daf
    write_scope(scopes, "tractate--one", "Chapter 1; One (Tractate 2a:1-3a:1)", [
        ("Tractate 2a:1", "מסכת ב׳ א:א׳", "תנורו של עכנאי\n\nThe oven of Akhnai"),
        ("Tractate 2a:2", "מסכת ב׳ א:ב׳", LONG)])
    write_scope(scopes, "tractate--two", "Chapter 2; Two (Tractate 2b:1-3a:1)", [
        ("Tractate 2b:1", "מסכת ב׳ ב:א׳", "לא בשמים היא\n\nIt is not in heaven")])
    write_scope(scopes, COMMENTS, "Tosafot on Tractate", [("Tosafot on Tractate 2a", "תוספות על מסכת ב׳ א", [
        ("Tosafot on Tractate 2a:2:1", "תוספות על מסכת ב׳ א:ב׳:א׳", "תימה מן התנור"),
        ("Tosafot on Tractate 2a:4:1", "תוספות על מסכת ב׳ א:ד׳:א׳", "וקשה דאם כן")]),
        ("Tosafot on Tractate 2b", "תוספות על מסכת ב׳ ב", [
            ("Tosafot on Tractate 2b:3:1", "תוספות על מסכת ב׳ ב:ג׳:א׳", "ויש לומר בשמים")])])
    write_scope(scopes, f"{COMMENTS}-by-perek", "Tosafot on Tractate", [
        ("Chapter 1 (Tosafot on Tractate 2a:1-2a:5)", "פרק קמא", "Tosafot on Tractate 2a:2:1, Tosafot on Tractate 2a:4:1"),
        ("Chapter 2 (Tosafot on Trac'tate 2b:1-2b:9)", "פרק שני", "Tosafot on Tractate 2b:3:1")])
    # a title whose slug is not the title in slug form, as for the shortened slugs
    write_scope(scopes, "annot-0f1e2d", "Annotations on the Laws of the Oven", [
        ("Annotations on the Laws of the Oven 1", "הגהות התנור א׳", "עוד על תנורו של עכנאי")])
    works = {"tosafot-on-tractate": ("Tosafot on Tractate", "תוספות על מסכת", ["Talmud", "Rishonim on Talmud"],
                                     [COMMENTS, f"{COMMENTS}-by-perek"]),
             "annot-0f1e2d": ("Annotations on the Laws of the Oven", "הגהות התנור", ["Halakhah"], ["annot-0f1e2d"]),
             "genesis": ("Genesis", "בראשית", ["Tanakh", "Torah"], ["genesis"]),
             "rashi-on-genesis": ("Rashi on Genesis", "רש\"י על בראשית", ["Tanakh", "Rishonim on Tanakh"],
                                  ["rashi-on-genesis"]),
             "tractate": ("Tractate", "מסכת", ["Talmud", "Bavli"], ["tractate--one", "tractate--two"])}
    cards = []
    for slug, (title, he, category, parts) in works.items():
        author = "Rashi" if slug.startswith("rashi") else ""
        cards.append(card("work", slug, title, he, category, author=author))
        rec = {"work": title, "slug": slug, "scopes": []}
        for p in parts:
            layout = "by-perek" if slug == "tractate" or p.endswith("-by-perek") else "default"
            cards.append(card("sub-scope", p, title, he, category, work=f"work:{slug}", layout=layout))
            rec["scopes"].append({"slug": p, "file": f"{p}.md", "sidecar": f"{p}.sidecar.jsonl", "layout": layout})
        (scopes / f"{slug}.scopes.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    (data / "cards.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cards),
                                      encoding="utf-8")

    def schema(title, he, address, **extra):
        return dict({"title": title, "heTitle": he, "schema": {
            "nodeType": "JaggedArrayNode", "addressTypes": address,
            "titles": [{"lang": "en", "text": title, "primary": True}, {"lang": "he", "text": he, "primary": True}]}},
            **extra)

    schemas = {
        "Genesis": schema("Genesis", "בראשית", ["Perek", "Pasuk"], titleVariants=["Bereshit"], alts={
            "Parasha": {"nodes": [{"wholeRef": "Genesis 1:1-2:1",
                                   "titles": [{"lang": "en", "text": "Bereshit"}, {"lang": "he", "text": "בראשית"}]}]}}),
        "Rashi_on_Genesis": schema("Rashi on Genesis", "רש\"י על בראשית", ["Perek", "Pasuk", "Integer"],
                                   collective_title={"en": "Rashi", "he": "רש\"י"}, base_text_titles=["Genesis"],
                                   authors=[{"en": "Rashi", "he": "רש\"י"}]),
        "Tractate": schema("Tractate", "מסכת", ["Talmud", "Integer"], titleVariants=["Masekhet"]),
        "Tosafot_on_Tractate": schema("Tosafot on Tractate", "תוספות על מסכת", ["Talmud", "Integer", "Integer"]),
    }
    for name, s in schemas.items():
        (snap / "schemas" / f"{name}.json").write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    (snap / "links" / "links0.csv").write_text(
        "Citation 1,Citation 2,Conection Type,Text 1,Text 2,Category 1,Category 2\n"
        "Rashi on Genesis 1:1:1,Genesis 1:1,commentary,Rashi on Genesis,Genesis,Tanakh,Tanakh\n", encoding="utf-8")
    links.build(snap, {"Genesis", "Rashi on Genesis"}, build / "links.sqlite", report=lambda m: None)
    kw.build(data, build, workers=0, report=lambda m: None)
    service = registry.Service(data, build, snapshot=snap)
    return service, data, build, snap


@pytest.fixture(scope="module")
def service(world):
    return world[0]


@pytest.fixture(scope="module")
def client(service):
    return TestClient(create_app(service, token=""))


def test_key_and_address_forms():
    assert key("רַשִׁ\"י, on Genesis!") == "רשי on genesis"
    assert gematria("טו") == 15 and gematria("רנג") == 253 and gematria("אור") is None
    assert parse_address("ב.", True) == (["2a"], []) and parse_address("ב:", True) == (["2b"], [])
    assert parse_address("ב׳ א:ג׳", True) == (["2a", "3"], [])
    assert parse_address("1:1-3", False) == (["1", "1"], ["1", "3"])
    assert parse_address("פרק א פסוק ג", False) == (["1", "3"], [])
    assert parse_address("and the light", False) is None


@pytest.mark.parametrize("query,ref", [
    ("Genesis 1:3", "Genesis 1:3"), ("Bereshit 1:1-3", "Genesis 1:1-3"), ("בראשית א:ג", "Genesis 1:3"),
    ("בראשית פרק א פסוק ג", "Genesis 1:3"), ("Genesis 1:1-2:1", "Genesis 1:1-2:1"),
    ("פרשת בראשית", "Genesis 1:1-2:1"), ("Rashi on Genesis 1:1", "Rashi on Genesis 1:1"),
    ("רש\"י בראשית א:א", "Rashi on Genesis 1:1"), ("Tractate 2a:1", "Tractate 2a:1"),
    ("Aliyah 1 (Genesis 1:1-1:3)", "Genesis 1:1-3"), ("מסכת ב.", "Tractate 2a"), ("Masekhet 2", "Tractate 2a-2b"), ("מסכת ב ע\"ב", "Tractate 2b"),
])
def test_resolve_ref(service, query, ref):
    assert service.call("resolve_ref", {"query": query}).get("ref") == ref


def test_missing_ref_is_200_with_nearest_real_refs(client):
    r = client.get("/resolve_ref", params={"q": "Genesis 99:1"})
    assert r.status_code == 200 and r.json()["not_found"]
    assert [n["ref"] for n in r.json()["nearest"]] == ["Genesis 2", "Genesis 2:1"]
    assert client.get("/get_content", params={"ref": "Genesis 99:1"}).json()["not_found"]
    assert client.get("/resolve_ref", params={"q": "Gensis"}).json()["nearest"][0]["ref"] == "Genesis"


def test_route_finds_scopes_from_several_queries_and_links(client, service):
    r = client.get("/route", params=[("q", "In the beginning Rabbi Isaac"), ("q", "אמר רבי יצחק")]).json()
    found = [c["scope"] for c in r["scopes"]]
    assert set(found[:2]) == {"rashi-on-genesis", "genesis"}          # the base text also comes through the link
    assert "linked" in r["scopes"][found.index("genesis")]["why"]
    assert all(c["sentence"] for c in r["scopes"])
    r = service.call("route", {"queries": ["light in Genesis 1:3"]})
    assert r["scopes"][0]["scope"] == "genesis" and r["refs"][0]["ref"] == "Genesis 1:3"


def test_route_keeps_two_scopes_a_work_and_its_limit(service):
    r = service.call("route", {"queries": ["oven heaven light earth creation"], "limit": 2})
    assert len(r["scopes"]) == 2


def test_get_structure_labels_pages_and_matches(service, monkeypatch):
    top = service.call("get_structure", {"scope": "genesis"})
    assert [(c["ref"], c["label_source"]) for c in top["children"]] == [("Genesis 1", "snippet"),
                                                                       ("Genesis 2", "summary")]
    assert "בְּרֵאשִׁ֖ית" in top["children"][0]["label"] and "began to create" in top["children"][0]["label"]
    one = service.call("get_structure", {"scope": "genesis", "node": "Genesis 1", "query": "let there be light"})
    assert one["children"][0]["ref"] == "Genesis 1:3" and "light" in one["children"][0]["match"]
    assert one["children"][0]["label_source"] == "text"
    monkeypatch.setattr(library, "PAGE_CHILDREN", 2)
    second = service.call("get_structure", {"scope": "genesis", "node": "Genesis 1", "page": 2})
    assert second["pages"] == 2 and [c["ref"] for c in second["children"]] == ["Genesis 1:3"]
    daf = service.call("get_structure", {"scope": "tractate--one", "node": "Tractate 2a"})
    assert [c["ref"] for c in daf["children"]] == ["Tractate 2a:1", "Tractate 2a:2"]


def test_get_content_whole_passage_range_daf_and_parts(service):
    assert "heaven and earth" in service.call("get_content", {"ref": "Genesis 1:1"})["text"]
    rng = service.call("get_content", {"ref": "Genesis 1:3-2:1"})["text"]
    assert "Let there be light" in rng and "were finished" in rng and "unformed" not in rng
    first = service.call("get_content", {"ref": "Tractate 2a"})
    assert first["parts"] > 1 and "oven of Akhnai" in first["text"]
    texts = [service.call("get_content", {"ref": "Tractate 2a", "part": p})["text"]
             for p in range(1, first["parts"] + 1)]
    assert all(library.tokens(t) <= library.PART_TOKENS for t in texts)
    assert sum(t.count("Paragraph 59") for t in texts) == 40
    assert service.call("get_content", {"ref": "Tractate 2a", "part": 99})["not_found"]
    across = service.call("get_content", {"ref": "Tractate 2a:2-2b:1"})
    last = service.call("get_content", {"ref": "Tractate 2a:2-2b:1", "part": across["parts"]})
    assert "not in heaven" in last["text"]


def test_a_rewritten_tree_file_is_noticed(world):
    service, data = world[0], world[1]
    path = data / "scopes" / "genesis.tree.json"
    before = path.read_text(encoding="utf-8")
    assert service.call("get_structure", {"scope": "genesis"})["children"][0]["label_source"] == "snippet"
    tree = json.loads(before)
    tree["structure"][0]["nodes"][0]["summary"] = "The six days"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(tree), encoding="utf-8")
    os.replace(tmp, path)
    try:
        child = service.call("get_structure", {"scope": "genesis"})["children"][0]
        assert (child["label"], child["label_source"]) == ("The six days", "summary")
    finally:
        path.write_text(before, encoding="utf-8")


def test_browsing_is_grouped_and_paged(service, monkeypatch):
    top = service.call("list_scopes", {})
    assert {i["work"] for i in top["items"]} == {"genesis", "rashi-on-genesis", "tractate", "tosafot-on-tractate",
                                                 "annot-0f1e2d"}
    assert [i["scope"] for i in service.call("list_scopes", {"work": "Tractate"})["items"]] == ["tractate--one",
                                                                                              "tractate--two"]
    assert service.call("list_scopes", {"category": "Tanakh/Torah"})["items"][0]["scope"] == "genesis"
    items = [{"work": f"w{i}", "about": "ספר " * 30} for i in range(400)]
    pages = library.paginate(items)
    assert len(pages) > 1 and sum(len(p) for p in pages) == 400
    assert all(library.tokens(json.dumps(p, ensure_ascii=False)) < 4000 for p in pages)
    assert service.call("list_scopes", {"category": "Nothing"})["not_found"]


def test_links_search_and_brief(service):
    got = service.call("get_links", {"ref": "Genesis 1:1"})
    assert got["total"] == 1 and got["links"][0]["ref"] == "Rashi on Genesis 1:1:1"
    hits = service.call("search_text", {"query": "עכנאי"})["hits"]
    assert hits[0]["ref"] == "Tractate 2a:1"
    b = service.call("brief", {"question": "What does Genesis 1:1 say?"})
    assert b["refs"][0]["ref"] == "Genesis 1:1" and b["open"][0] == "Genesis 1:1"
    assert b["links"][0]["ref"] == "Rashi on Genesis 1:1:1" and 0 < len(b["scopes"]) <= 8


@pytest.mark.parametrize("query,ref", [
    ("בראשית א׳:ה׳", None), ("בראשית ד׳:א׳", None), ("Tractate 4", None),
    ("תוספות על מסכת ב׳ א:ד׳:א׳", "Tosafot on Tractate 2a:4:1"), ("Tosafot on Tractate ד׳ א", None),
])
def test_geresh_numerals_are_numbers_not_the_divine_name(service, query, ref):
    assert parse_address("א׳:ה׳", False) == (["1", "5"], []) and parse_address("ד׳ א", True) == (["4a"], [])
    assert parse_address("ה' ד'", False) == (["5", "4"], []) and parse_address("ה׳:ד׳-ה׳", False) == (
        ["5", "4"], ["5", "5"])
    got = service.call("resolve_ref", {"query": query})
    if ref:
        assert got["ref"] == ref
    else:          # read as an address: it names what was tried, not a look-alike title
        assert got["not_found"] and got["tried"]


def test_long_numerals_and_daf_71():
    assert parse_address("א׳קס״ח:א׳", False) == (["1168", "1"], [])
    assert parse_address("ב׳נ״ו", False) == (["2056"], [])
    assert parse_address("ע״א ב", True) == (["71b"], []) and parse_address("דף ע״א", True) == (["71"], [])
    assert parse_address("ב ע״א", True) == (["2a"], []) and parse_address("דף ב עמוד ב", True) == (["2b"], [])


def test_geresh_numerals_in_a_question(service):
    found = service.refs.mentions("מה כתוב בתוספות על מסכת ב׳ א:ד׳:א׳")
    assert [m["ref"] for m in found if m["type"] == "ref"] == ["Tosafot on Tractate 2a:4:1"]


def test_a_perek_with_no_comment_on_its_ends_is_cut_to_what_exists(service):
    top = service.call("get_structure", {"scope": f"{COMMENTS}-by-perek"})
    first, second = (service.call("get_content", {"ref": c["ref"]}) for c in top["children"])
    assert "תימה" in first["text"] and "וקשה" in first["text"] and "ויש לומר" not in first["text"]
    assert "ויש לומר" in second["text"] and "תימה" not in second["text"]


def test_a_range_past_the_comments_is_cut_and_says_so(service):
    got = service.call("resolve_ref", {"query": "Tosafot on Tractate 2a:1-2a:5"})
    assert (got["start"], got["end"]) == ("Tosafot on Tractate 2a:2:1", "Tosafot on Tractate 2a:4:1")
    assert got["ref"] == "Tosafot on Tractate 2a:2:1-4:1"
    assert service.call("resolve_ref", {"query": got["ref"]})["ref"] == got["ref"]
    out = service.call("get_content", {"ref": "Tosafot on Tractate 2a:3-2b:9"})
    assert "וקשה" in out["text"] and "ויש לומר" in out["text"] and "תימה" not in out["text"]
    assert "Cut to" in out["note"]
    assert service.call("get_content", {"ref": "Tosafot on Tractate 7a:1-8a:1"})["not_found"]
    assert service.call("get_content", {"ref": "Tosafot on Tractate 2a:9"})["not_found"]


@pytest.mark.parametrize("work", ["Annotations on the Laws of the Oven", "annotations on the laws of the oven",
                                  "הגהות התנור", "annot-0f1e2d"])
def test_search_within_a_work_named_by_slug_or_title(service, work):
    hits = service.call("search_text", {"query": "עכנאי", "work": work})["hits"]
    assert {h["scope"] for h in hits} == {"annot-0f1e2d"}


@pytest.mark.parametrize("work", ["ספר שאינו", "No Such Book"])
def test_search_within_an_unknown_work_is_not_found_not_unfiltered(service, work):
    got = service.call("search_text", {"query": "light", "work": work})
    assert got["not_found"] and "hits" not in got


@pytest.mark.parametrize("name", ["../../etc/passwd", "genesis/../../cards", "/etc/passwd", "genesis.md"])
def test_unknown_or_traversing_scopes_are_refused(client, name):
    for tool in ("get_structure", "search_text"):
        params = {"scope": name, **({"q": "light"} if tool == "search_text" else {})}
        assert client.get(f"/{tool}", params=params).json()["not_found"]


def test_bad_input_and_token(client, service):
    assert client.get("/get_structure").status_code == 400
    assert client.get("/route", params={"q": "x", "limit": "many"}).status_code == 400
    assert client.get("/nothing").status_code == 404
    assert client.post("/search_text", json={"query": "light"}).json()["hits"]
    locked = TestClient(create_app(service, token="secret"))
    assert locked.get("/search_text", params={"q": "light"}).status_code == 401
    assert locked.get("/search_text", params={"q": "light"},
                      headers={"Authorization": "Bearer secret"}).status_code == 200
    assert locked.get("/health").status_code == 200


def test_every_tool_is_offered_read_only_on_both_transports(service):
    names = {"brief", "resolve_ref", "search_text", "route", "list_scopes", "get_structure", "get_content",
             "get_links", "reading_plan", "other_works"}
    for transport in registry.BOTH:
        assert {t.name for t in registry.offered(transport)} == names


def test_mcp_over_stdio(world):
    from mcp import Client, StdioServerParameters
    from mcp.client.stdio import stdio_client
    _, data, build, snap = world
    server = StdioServerParameters(command=sys.executable, args=["-m", "spi.cli", "mcp"], cwd=str(REPO),
                                   env=dict(os.environ, SPI_DATA_DIR=str(data), SPI_BUILD_DIR=str(build),
                                            SPI_SNAPSHOT_DIR=str(snap)))

    async def run():
        async with Client(stdio_client(server), read_timeout_seconds=60) as c:
            assert len((await c.list_tools()).tools) == 10
            ok = await c.call_tool("get_content", {"ref": "Genesis 1:3"})
            assert "light" in json.loads(ok.content[0].text)["text"]
            assert (await c.call_tool("get_content", {})).is_error

    asyncio.run(run())


def test_with_server_refuses_a_busy_port(tmp_path):
    import http.server
    import threading
    if not shutil.which("curl"):
        pytest.skip("no curl")

    class Ok(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = subprocess.run(["bash", str(REPO / "scripts" / "with-server.sh"), str(srv.server_port), "true"],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 1 and "already answers" in r.stderr
    finally:
        srv.shutdown()


def test_labels_pass_over_markers():
    assert library.snippet_label(["[ד]", "אמר רבי"]) == ("אמר רבי", "text")
    assert library.snippet_label(["[תקס\"ג]"]) == ("[תקס\"ג]", "text")
    assert library.snippet_label(["(ב-ג)", "", "and he said"])[0] == "and he said"


def test_structure_pages_are_cut_by_size(service, monkeypatch):
    whole = service.call("get_structure", {"scope": "genesis", "node": "Genesis 1"})
    monkeypatch.setattr(library, "PAGE_LIMIT", library.PAGE_SPARE + 1)          # no room: one child a page
    service.lib._pages.clear()
    seen = []
    for page in range(1, len(whole["children"]) + 1):
        answer = service.call("get_structure", {"scope": "genesis", "node": "Genesis 1", "page": page})
        assert answer["pages"] == len(whole["children"])
        seen += answer["children"]
    assert seen == whole["children"]


def test_suggest_from_many_threads(service):
    service.refs._primary_titles = None
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(service.refs.suggest, ["Genesiss"] * 32))
    assert all(a == answers[0] for a in answers)


def test_search_text_pages_the_ranked_candidates(service):
    every = service.call("search_text", {"query": "עכנאי", "limit": 30})
    assert (every["page"], every["total"], every["more"]) == (1, len(every["hits"]), False)
    assert every["total"] >= 2 and "note" not in every
    pages = [service.call("search_text", {"query": "עכנאי", "limit": 1, "page": n})
             for n in range(1, every["total"] + 1)]
    assert [p["hits"][0]["ref"] for p in pages] == [h["ref"] for h in every["hits"]]
    assert [p["more"] for p in pages] == [True] * (every["total"] - 1) + [False]
    past = service.call("search_text", {"query": "עכנאי", "limit": 1, "page": every["total"] + 1})
    assert past["not_found"] and f"of {every['total']} does not exist" in past["error"]
    nothing = service.call("search_text", {"query": "zzzz"})
    assert (nothing["hits"], nothing["total"], nothing["more"]) == ([], 0, False)


def test_search_text_says_when_the_total_is_capped(service, monkeypatch):
    monkeypatch.setattr(kw, "CANDIDATES", 1)
    got = service.call("search_text", {"query": "עכנאי", "limit": 1})
    assert got["total"] == 1 and not got["more"] and "1 best" in got["note"]
    past = service.call("search_text", {"query": "עכנאי", "limit": 1, "page": 2})
    assert past["not_found"] and "only the best 1 matches are ranked" in past["error"]


def test_search_text_has_no_cap_note_when_nothing_was_cut(service, monkeypatch):
    total = service.call("search_text", {"query": "עכנאי"})["total"]
    monkeypatch.setattr(kw, "CANDIDATES", total)
    got = service.call("search_text", {"query": "עכנאי"})
    assert got["total"] == total and "note" not in got
