"""Call every tool the registry offers on a transport, with known inputs.

    uv run python scripts/mcp-smoke.py                      # a stdio server of this repo
    uv run python scripts/mcp-smoke.py --http URL [--token T]

Prints `tools called: N errors: E empty: Z offered: <names>`. A result counts as empty when
get_content("Genesis 1:1") or search_text("בראשית ברא") comes back empty.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import httpx2  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from search import registry  # noqa: E402

INPUTS = {
    "brief": {"question": "בראשית ברא"},
    "resolve_ref": {"query": "Genesis 1:1"},
    "search_text": {"query": "בראשית ברא"},
    "route": {"queries": ["בראשית ברא", "Rashi on the creation of light"]},
    "list_scopes": {},
    "get_structure": {"scope": "genesis", "query": "light"},
    "get_content": {"ref": "Genesis 1:1"},
    "get_links": {"ref": "Genesis 1:1"},
    "reading_plan": {"work": "Jonah"},
    "other_works": {"work": "Rashi on Genesis", "queries": ["משה"]},
}
# what must not be empty in an answer
MUST_HOLD = {"get_content": "text", "search_text": "hits", "reading_plan": "readers", "other_works": "hits"}


async def run(transport) -> int:
    called = errors = empty = 0
    async with Client(transport, read_timeout_seconds=180) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        expected = [t.name for t in registry.offered("http" if ARGS.http else "stdio")]
        if sorted(names) != sorted(expected):
            print(f"the server offers {names}, the registry {expected}", file=sys.stderr)
            errors += 1
        for name in names:
            if name not in INPUTS:
                print(f"{name}: no known input", file=sys.stderr)
                errors += 1
                continue
            result = await client.call_tool(name, INPUTS[name])
            called += 1
            text = "".join(c.text for c in result.content if c.type == "text")
            answer = json.loads(text) if not result.is_error else {}
            if result.is_error or answer.get("not_found"):
                print(f"{name}: {text[:200]}", file=sys.stderr)
                errors += 1
            if name in MUST_HOLD and not answer.get(MUST_HOLD[name]):
                empty += 1
    print(f"tools called: {called} errors: {errors} empty: {empty} offered: {','.join(names)}")
    return 1 if errors or empty else 0


async def main() -> int:
    if not ARGS.http:
        server = StdioServerParameters(command=sys.executable, args=["-m", "spi.cli", "mcp"], cwd=str(REPO),
                                       env=dict(os.environ))
        return await run(stdio_client(server))
    headers = {"Authorization": f"Bearer {ARGS.token}"} if ARGS.token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=180, follow_redirects=True) as http:
        return await run(streamable_http_client(ARGS.http, http_client=http))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", metavar="URL")
    parser.add_argument("--token")
    ARGS = parser.parse_args()
    sys.exit(asyncio.run(main()))
