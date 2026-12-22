#!/usr/bin/env python3
"""The plugin's one MCP server, in either of two modes (standard library only).

stdio (no search_url): becomes `uv run --project <repo> ... spi.cli mcp` (that is, `spi mcp`), over the repository's data.
HTTP (search_url set): passes each JSON-RPC line from stdin to that streamable HTTP endpoint and writes the answers
back, with the bearer token when search_token is set.
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def setting(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    return "" if value.startswith("${") else value          # an unset option can arrive unsubstituted


def repo() -> Path:
    # <repo>/agent/plugin/search_server.py, also when reached through the marketplace's link
    return Path(os.environ.get("SPI_REPO") or Path(__file__).resolve().parents[2])


def run_local() -> None:
    root = repo()
    if not (root / "pyproject.toml").is_file():
        sys.exit(f"sefaria-pageindex: no repository at {root}. Set the plugin's search_url, or SPI_REPO.")
    # `-m` from the repository: its packages import even in an environment installed before they existed
    os.execvp("uv", ["uv", "run", "--quiet", "--project", str(root), "--directory", str(root), "python", "-m",
                     "spi.cli", "mcp"])


def messages(body: bytes, content_type: str):
    if "text/event-stream" in content_type:
        for line in body.decode("utf-8").splitlines():
            if line.startswith("data:") and line[5:].strip():
                yield line[5:].strip()
    elif body.strip():
        yield body.decode("utf-8").strip()


def bridge(url: str, token: str, inp=None, out=None) -> None:
    inp, out = inp or sys.stdin, out or sys.stdout
    session, protocol = "", ""
    for line in inp:
        if not line.strip():
            continue
        request_id = None
        try:
            message = json.loads(line)
            request_id = message.get("id")
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                       "User-Agent": "sefaria-pageindex-plugin"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if session:
                headers["Mcp-Session-Id"] = session
            if protocol:
                headers["MCP-Protocol-Version"] = protocol
            request = urllib.request.Request(url, data=line.strip().encode("utf-8"), headers=headers)
            with urllib.request.urlopen(request, timeout=180) as response:
                session = response.headers.get("Mcp-Session-Id") or session
                answers = list(messages(response.read(), response.headers.get("Content-Type", "")))
            for text in answers:
                if message.get("method") == "initialize":
                    protocol = (json.loads(text).get("result") or {}).get("protocolVersion", protocol)
                out.write(text + "\n")
        except (OSError, ValueError) as error:              # URLError and HTTPError are OSError
            if request_id is None:
                continue
            why = f"search service: {type(error).__name__} {getattr(error, 'code', '')}".strip()
            out.write(json.dumps({"jsonrpc": "2.0", "id": request_id,
                                  "error": {"code": -32000, "message": why}}) + "\n")
        out.flush()


def main() -> None:
    url = setting("SPI_SEARCH_URL")
    if url:
        bridge(url, setting("SPI_SEARCH_TOKEN"))
    else:
        run_local()


if __name__ == "__main__":
    main()
