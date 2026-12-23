# sefaria-pageindex

Search the whole Sefaria library through its PageIndex trees, without vectors. Ask with
`/sefaria-pageindex:search <question>`.

A lead writes queries in Hebrew, Aramaic and English, routes them to scopes, sends librarians (Sonnet) to pick
places in the trees and readers (Haiku) to quote them, and answers with citations. A question about one work is
instead read whole: `reading_plan` cuts it into ranges and up to eight readers cover all of it;
`other_works` then looks for the subject in the author's other works.

## Install

From a clone of the repository:

    /plugin marketplace add <repo>/agent/marketplace
    /plugin install sefaria-pageindex@sefaria-pageindex

## The search service

- **stdio mode** (default): leave `search_url` empty. The plugin runs `spi mcp` through `uv run --project <repo>`, so it needs
  `uv`, the repository, the downloaded library and its index (see the repository README). A marketplace added from a local path loads the plugin in place; if yours
  does not, set `SPI_REPO` to the repository.
- **HTTP mode**: set `search_url` to the `/mcp` URL of a hosted service and `search_token` to your token. Only
  `python3` is needed.

## Limits

A plain Claude Code install has no SDK rails: the dollar and turn limits, the sub-agent cap, the idle timeout, the
fallback answer and the code quote check apply only where our runner hosts the plugin (`spi ask`, the eval and the
app). In a plain install, your own Claude Code limits are the only limits.

## Trace

`hooks/trace.py` appends events to `<plugin data>/runs/<session>.jsonl` (mode 600) and nothing else. In a plain
install it writes nothing until the session calls a search tool, traces only this plugin's sub-agents, and keeps the
length of prompts, reports and answers, not their text. `SPI_TRACE_PROMPTS=1` keeps the text; `spi ask` always does.
`python3 hooks/trace.py map <file>` prints the search map.
