"""A real install from the local marketplace into a temporary config directory, never the user's own, then both
modes of the plugin's one server."""
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import claude_agent_sdk
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from search import registry

REPO = Path(__file__).resolve().parents[1]
MARKETPLACE = REPO / "agent" / "marketplace"
# the CLI the SDK ships: the one on PATH may be a wrapper that picks its own config directory
CLI = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
NAME = "sefaria-pageindex@sefaria-pageindex"


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / "config")}

    def cli(*args):
        done = subprocess.run([str(CLI), *args], env=env, cwd=home, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    cli("plugin", "marketplace", "add", str(MARKETPLACE))
    cli("plugin", "install", NAME)
    return cli, home / "config"


def test_installs_into_the_temporary_config_without_errors(installed):
    cli, config = installed
    plugin = next(p for p in json.loads(cli("plugin", "list", "--json")) if p["id"] == NAME)
    assert plugin["enabled"] and not plugin.get("errors")
    assert Path(plugin["installPath"]).is_relative_to(config)
    details = cli("plugin", "details", NAME)
    for part in ("search", "librarian", "reader"):
        assert part in details


def server_script(cli) -> Path:
    """The script Claude Code would start for the installed plugin."""
    line = next(ln for ln in cli("mcp", "list").splitlines() if ln.startswith("plugin:sefaria-pageindex:search"))
    return Path(re.search(r"python3 (\S+search_server\.py)", line).group(1))


async def use(script: Path, **extra):
    params = StdioServerParameters(command=sys.executable, args=[str(script)],
                                   env=dict({"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}, **extra))
    async with Client(stdio_client(params), read_timeout_seconds=150) as client:
        names = sorted(t.name for t in (await client.list_tools()).tools)
        answer = await client.call_tool("get_content", {"ref": "Genesis 1:1"})
        return names, json.loads(answer.content[0].text)


def test_stdio_mode_serves_the_repository(installed):
    cli, _ = installed
    names, answer = asyncio.run(use(server_script(cli)))
    assert names == sorted(t.name for t in registry.offered("stdio"))
    assert answer["ref"] == "Genesis 1:1" and answer["text"]


def test_http_mode_passes_the_token_to_the_hosted_service(installed):
    cli, _ = installed
    script = server_script(cli)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "spi.cli", "mcp", "--http", "--port", str(port)], cwd=REPO,
                              env=dict(os.environ, SPI_HTTP_TOKEN="test-token"))
    try:
        for _ in range(600):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2)
                break
            except OSError:
                assert server.poll() is None
                time.sleep(0.2)
        url = f"http://127.0.0.1:{port}/mcp"
        names, answer = asyncio.run(use(script, SPI_SEARCH_URL=url, SPI_SEARCH_TOKEN="test-token"))
        assert names == sorted(t.name for t in registry.offered("http")) and answer["text"]
        with pytest.raises(Exception):
            asyncio.run(use(script, SPI_SEARCH_URL=url, SPI_SEARCH_TOKEN="wrong"))
    finally:
        server.terminate()
        server.wait(timeout=30)
