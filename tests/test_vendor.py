import asyncio
import socket
import sys

from vendor.pageindex.page_index_md import md_to_tree

MD = """# Book
intro line
## פרק א
טקסט עברי
### Section 1.1
English text here
## Chapter B
more text
"""


def _flat(nodes):
    for n in nodes:
        yield n
        yield from _flat(n.get("nodes", []))


def test_md_to_tree_offline(tmp_path, monkeypatch):
    real_socket = socket.socket

    def guarded(family=socket.AF_INET, *a, **k):
        # asyncio's loop needs a local AF_UNIX socketpair; anything else is network.
        if family != socket.AF_UNIX:
            raise AssertionError("network used")
        return real_socket(family, *a, **k)

    def boom(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", guarded)
    monkeypatch.setattr(socket, "create_connection", boom)
    f = tmp_path / "doc.md"
    f.write_text(MD, encoding="utf-8")
    res = asyncio.run(md_to_tree(str(f), if_thinning=False, if_add_node_summary="no",
                                 if_add_node_text="yes", if_add_node_id="yes"))
    assert res["doc_name"] == "doc"
    top = res["structure"]
    assert [n["title"] for n in top] == ["Book"]
    kids = top[0]["nodes"]
    assert [n["title"] for n in kids] == ["פרק א", "Chapter B"]
    assert kids[0]["nodes"][0]["title"] == "Section 1.1"
    assert [n["line_num"] for n in _flat(top)] == [1, 3, 5, 7]
    assert [n["node_id"] for n in _flat(top)] == ["0000", "0001", "0002", "0003"]
    # text runs to the next heading of any level
    assert top[0]["text"] == "# Book\nintro line"
    assert kids[0]["text"] == "## פרק א\nטקסט עברי"
    assert kids[0]["nodes"][0]["text"] == "### Section 1.1\nEnglish text here"
    assert kids[1]["text"] == "## Chapter B\nmore text"


def test_no_litellm_imported():
    import vendor.pageindex.page_index_md  # noqa: F401

    assert "litellm" not in sys.modules
