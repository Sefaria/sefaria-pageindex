# Connect PageIndex to Claude

PageIndex searches the Sefaria library through the books' tables of contents. It reads a book's structure, picks
places, opens the passages and quotes them with their refs. Keyword search and Sefaria's links help find where to
look. It does not use embeddings.

The search runs on your own computer, on a copy of the library that you download. This page shows how to let Claude
use it.

## Two ways

| | What you get | Where it works |
|---|---|---|
| **Plugin** (recommended) | Eight search tools, the command `/sefaria-pageindex:search`, and helpers that find places and quote them | Claude Code |
| **MCP server only** | The same eight tools. Claude decides how to use them | Claude Code, or the Claude desktop app |

## What you need

- Claude Code (or the Claude desktop app, for MCP only).
- git, Python 3.12, [uv](https://docs.astral.sh/uv/) and the `zstd` command.
- Disk space. You can start with one part of the library. Tosefta is a small one. The whole library is about 850 MB
  to download and about 7 GB unpacked, plus the indexes.

These steps were tested on Linux. They were not tested on Mac, Windows or the desktop app.

## The setup prompt

Paste this into Claude Code. Claude asks which way you want before it changes anything.

```text
Help me connect Sefaria's PageIndex search to Claude. It searches the Sefaria library through the books' tables of contents and quotes the passages it opens. The code and README are at https://github.com/Sefaria/sefaria-pageindex

First ask me which way I want, and wait for my answer:
1. Plugin for Claude Code (recommended): the search tools, the command /sefaria-pageindex:search, and helpers that find places and quote them.
2. MCP server only: the same search tools in Claude Code or in the Claude desktop app, without the command and the helpers.

Then, before you change anything:
- If you can't run commands on my computer, say so. Tell me to paste this prompt into Claude Code, or give me the steps to run myself.
- Check that git, uv and zstd are installed. Tell me what is missing, and ask before you install it.
- Ask where to put the folder and which parts of the library I want. Show me the free disk space. Suggest one part to start with; the whole library is about 850 MB to download and 7 GB unpacked, plus the indexes.

Set up the search (both ways):
  git clone https://github.com/Sefaria/sefaria-pageindex
  cd sefaria-pageindex
  uv sync
  python3 scripts/fetch-library.py --list
  python3 scripts/fetch-library.py <the parts I chose>
  uv run spi kw build
Optional, for the links between texts (a few minutes and about 3 GB of disk). Ask me first:
  python3 scripts/fetch-library.py links
  uv run spi links build --list all

If I chose the plugin (use the folder's full path, and leave its search address and token empty):
  claude plugin marketplace add "<folder>/agent/marketplace"
  claude plugin install sefaria-pageindex@sefaria-pageindex

If I chose MCP in Claude Code:
  claude mcp add --scope user sefaria-pageindex -- uv run --quiet --project "<folder>" --directory "<folder>" spi mcp
If I chose MCP in the Claude desktop app: add the same command to claude_desktop_config.json, with the full path of uv. Keep everything that is already in the file, show me the change first, and tell me to restart the app.

Then ask if I also want Sefaria's own public MCP server. It is optional and off unless I say yes. It needs no token and no download, and adds topic pages, dictionaries, translations and the calendar. It has no semantic search. If I say yes, in Claude Code:
  claude mcp add --transport http --scope user sefaria https://mcp.sefaria.org/mcp
In the desktop app, tell me how to add https://mcp.sefaria.org/mcp there.

Check the setup:
- Run a keyword search with words from a part I downloaded (for Tosefta: uv run spi kw "תפילת השחר") and show me what came back.
- In Claude Code, run claude mcp list. The server is plugin:sefaria-pageindex:search (plugin) or sefaria-pageindex (MCP only) and should show as connected. If it says it was not checked, tell me to type /mcp inside Claude Code. If it failed, run uv run spi mcp in the folder and show me the reason.
- Give me one question whose answer is in the parts I chose. Tell me to restart and ask it (with the plugin: /sefaria-pageindex:search followed by the question), and to look for calls to get_structure and get_content. Without such calls the answer did not come from the library. Then I should open one cited reference on sefaria.org and compare the quote.

At the end, tell me plainly what you did not check. Never ask me to paste a password or a token into this chat.
```

To do it by hand, run the commands in the prompt. The [README](../README.md) explains them. If you download another
part later, run `uv run spi kw build --fresh`.

## Check that it works

1. **The connection.** Start Claude Code and type `/mcp`, or run `claude mcp list` in a folder where you have already
   used Claude Code. The server should show as connected. Its name is `plugin:sefaria-pageindex:search` for the
   plugin, and `sefaria-pageindex` for MCP only.
2. **The use.** Ask a question whose answer is in the part you downloaded. For example, with Tosefta:
   `/sefaria-pageindex:search According to the Tosefta, until when may one say the morning prayer?`
   (with MCP only, ask without the command). While Claude works you should see calls to PageIndex's tools, such as
   `get_structure` and `get_content`. With the plugin, some of them run inside the helpers. An answer without such
   calls came from Claude's memory, not from the library. What Claude says about its own search is not proof.
3. **The truth.** Open one cited reference on [sefaria.org](https://www.sefaria.org) and compare the quote word for
   word.

## If it does not connect

The usual reasons are that the keyword index was not built, or that the folder was moved. The server then stops at
startup, and Claude shows "Failed to connect" or "Connection closed".

- Run `uv run spi mcp` in the folder. It prints the reason. For example, it may say that there is
  no keyword index and ask you to run `spi kw build`. If it starts and only waits, the server itself is fine. Stop it with Ctrl+C.
- If you moved the folder, remove the plugin or server and add it again with the new path.

## Limits

- This gives Claude PageIndex's search. It is not every search that Sefaria has.
- PageIndex has keyword search, tables of contents, passages and links. It has no semantic search, topics or
  dictionaries.
- Topic questions in Hebrew are a known weak spot. See the [README](../README.md#state).
- Asking a question uses your Claude subscription or costs money. Setup and keyword search do not.
- The texts keep their own licences, some of them non-commercial. See [NOTICE](../NOTICE).

### Optional: Sefaria's own MCP server

Sefaria has a public MCP server. It needs no token and no download. It adds topic pages, dictionaries, translations
and the calendar. It has no semantic search either. In Claude Code:

```bash
claude mcp add --transport http --scope user sefaria https://mcp.sefaria.org/mcp
```
