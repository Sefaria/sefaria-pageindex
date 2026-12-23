# sefaria-pageindex

Search the Sefaria library without embeddings. Each book is a tree (a table of contents down to the single passage).
A search reads the tables of contents, picks places, reads the passages and answers with citations. Keyword (BM25)
search and Sefaria's links help find where to look.

The repository holds the code. The library itself is downloaded as separate archives.

## What is in it

- `corpus/`, `index/`: turn Sefaria's public export into markdown, a sidecar and a PageIndex tree per scope, then a
  keyword index and a link index.
- `search/`, `spi/`: a read-only search service (HTTP and MCP) and the `spi` command.
- `agent/plugin/`: a Claude Code plugin that searches by reading tables of contents.
- `jobs/`: the job that writes the node summaries.
- `eval/`: question sets written from the texts.
- `vendor/pageindex/`: the PageIndex markdown parser (MIT), at a pinned commit.

A *scope* is one tree: a book, a tractate, a commentary on one book, or a part of a very large work.

## A tree

The start of `data/scopes/jonah.tree.json`, cut short:

```json
{"title": "Jonah 1", "ref": "Jonah 1", "node_id": "0001", "line_num": 3,
 "summary": "God tells Jonah to proclaim judgment on Nineveh. Jonah flees by ship from Joppa toward Tarshish. A storm rises, and lots fall on Jonah. He tells the sailors to throw him overboard. They do, the sea calms, and they fear God, sacrifice, and make vows.",
 "note": "יונה בורח מפני ה' לתרשיש ולא הולך לנינוה, ומתעורר סער בים. הדמויות: יונה, ה', המלחים, רב החבל. הגורל נופל על יונה, והם מטילים אותו אל הים והים נח.",
 "note_source": "catalogue",
 "nodes": [{"title": "Jonah 1:1", "ref": "Jonah 1:1", "node_id": "0002", "line_num": 5}]}
```

A node can carry a `summary`, a catalogue `note`, both, or neither. `line_num` points into `jonah.md`, which holds
the text: the original first (Hebrew or Aramaic in nearly every book), then a translation where Sefaria has one.

## State

- 6,606 works, 13,143 scopes, about 4.8 million tree nodes.
- **Summaries cover only part of the nodes**: 85,909 nodes (about 8% of the 1.07 million nodes that have children).
  They are machine-written and not reviewed. They are only for finding passages.
- **Notes**: 98,552 tree nodes carry a catalogue note. `notes.jsonl` holds 103,223 notes, one per line, with the
  fields `ref`, `note`, `level` and `work` (several notes can share a ref). The notes are not reviewed either.
- **An answer must quote the source text.** A summary or a note is never a source.
- Measured results are in [reports/acceptance.md](reports/acceptance.md): known-phrase search finds the passage in
  the top 10 for 98.1% of 6,435 works; routing puts a right scope among the candidates for 55 of 60 questions
  (Hebrew 26 of 30, English 29 of 30). These were measured on the maintainers' build before most summaries were
  added, and were not measured again on these archives.
- **Which version is the main text:** the original, in the version Sefaria shows first among its primary ones, never a
  machine translation. [config/main-text.json](config/main-text.json) lists the corrections and the accepted
  exceptions with their reasons. `python scripts/main_text.py check` compares every work that has one chosen
  version with sefaria.org; run it before a library release. A few second texts (translations) in Sefaria's export are machine-made.
- **Known weak spot: topic questions in Hebrew.** A question that describes a subject in other words than the
  text's often does not reach the passage.

## Install

You need Python 3.12, [uv](https://docs.astral.sh/uv/), the `zstd` command and disk space: the whole library unpacks
to about 7 GB, and the indexes come on top of that.

```bash
git clone <this repository> sefaria-pageindex
cd sefaria-pageindex
uv sync
```

## Download the library

```bash
python3 scripts/fetch-library.py --list                  # the archive names
python3 scripts/fetch-library.py tanakh links            # one category and the links
python3 scripts/fetch-library.py                         # everything
```

The script downloads from the release (`--from <url or folder>` or `SPI_RELEASE_URL` to change it), checks each
archive against `release.sha256` in this repository, unpacks it, and writes `data/cards.jsonl` for the works you
have. `common` (cards and schemas) is always fetched.

## Build the index

```bash
uv run spi kw build                  # keyword index, in build/
uv run spi links build --list all    # link index; needs the `links` archive
```

Start with one category. A build of the whole library has about 4.2 million documents and takes much longer.
After you fetch another category, run `uv run spi kw build --fresh` again.

## Search

```bash
uv run spi kw "ויקרא יונה מבטן הדגה"      # keyword search
uv run spi serve                         # HTTP service on 127.0.0.1:8726
uv run spi mcp                           # the same tools as an MCP server (stdio)
```

## Ask a question

To set this up with Claude's help, as a plugin or an MCP server, see [Connect PageIndex to Claude](docs/connect-to-claude.md).

In Claude Code, from the clone:

```
/plugin marketplace add <path to the clone>/agent/marketplace
/plugin install sefaria-pageindex@sefaria-pageindex
/sefaria-pageindex:search Why did Jonah flee?
```

Or from the command line, with a Claude sign-in (`CLAUDE_CODE_OAUTH_TOKEN` or `CLAUDE_CONFIG_DIR`, in the
environment or in `~/.config/sefaria-pageindex/claude.env`; `scripts/set-claude-auth.sh` writes that file):

```bash
uv run spi ask "Why did Jonah flee?"
```

Both use a model and cost money or subscription quota. The rest of the commands above do not.

## Tests

```bash
uv run pytest --ignore=tests/test_agent_live.py
```

`tests/test_agent_live.py` calls a model. `tests/test_prototypes.py` needs Sefaria's export
(`uv run spi snapshot`) and is skipped without it. `tests/test_plugin_install.py` needs a built index.

## Licences

See [NOTICE](NOTICE). The texts keep their own licences, some of them non-commercial. The code is free to use under the [MIT licence](LICENSE).
