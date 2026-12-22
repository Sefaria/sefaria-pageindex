"""The limits of the two HTTP transports: a bounded number of calls, a bounded wait, a rate for each token."""
import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from search import mcp_server, registry
from search.app import create_app

AUTH = {"Authorization": "Bearer secret"}


class Slow:
    """A service whose calls stay open until the test lets them go."""

    def __init__(self):
        self.gate = threading.Event()

    def call(self, name, args):
        self.gate.wait(10)
        return {"ok": True}


def app_for(kind, service, host):
    if kind == "http":
        return create_app(service, token="secret", host=host)
    return mcp_server.http_app(service, host, "secret")


def request(client, kind):
    if kind == "http":
        return client.get("/route", params={"q": "x"}, headers=AUTH)
    return client.post("/mcp", json={}, headers=AUTH)


@pytest.mark.parametrize("queued", [0, 1])
def test_calls_over_the_limit_get_429_after_a_bounded_wait(monkeypatch, queued):
    monkeypatch.setenv("SPI_MAX_CONCURRENT", "1")
    monkeypatch.setenv("SPI_MAX_QUEUE", str(queued))
    monkeypatch.setenv("SPI_QUEUE_SECONDS", "1")
    service = Slow()

    async def go():
        transport = httpx.ASGITransport(app=create_app(service, token="secret"))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            first = asyncio.ensure_future(request(client, "http"))
            await asyncio.sleep(0.2)
            over = await asyncio.wait_for(request(client, "http"), 5)
            service.gate.set()
            return (await first), over

    first, over = asyncio.run(go())
    assert (first.status_code, over.status_code, over.headers["retry-after"]) == (200, 429, "1")


def test_a_queued_call_runs_when_a_slot_is_free(monkeypatch):
    monkeypatch.setenv("SPI_MAX_CONCURRENT", "2")
    service = Slow()

    async def go():
        transport = httpx.ASGITransport(app=create_app(service, token="secret"))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            calls = [asyncio.ensure_future(request(client, "http")) for _ in range(12)]
            await asyncio.sleep(0.2)
            service.gate.set()
            return [r.status_code for r in await asyncio.gather(*calls)]

    assert asyncio.run(go()) == [200] * 12


@pytest.mark.parametrize("kind", ["http", "mcp"])
def test_the_rate_applies_only_to_a_non_local_address(monkeypatch, kind):
    monkeypatch.setenv("SPI_RATE_PER_MINUTE", "2")
    service = Slow()
    service.gate.set()
    for host, limited in (("0.0.0.0", True), ("127.0.0.1", False)):
        # the MCP app needs its lifespan, and checks the Host header on a local address
        with TestClient(app_for(kind, service, host), base_url="http://127.0.0.1:8000") as client:
            assert client.get("/health").status_code == 200
            got = [request(client, kind) for _ in range(3)]
        assert [r.status_code == 429 for r in got] == [False, False, limited]
        if limited:
            assert 1 <= int(got[-1].headers["retry-after"]) <= 60


def test_requests_without_the_token_do_not_use_up_its_rate(monkeypatch):
    monkeypatch.setenv("SPI_RATE_PER_MINUTE", "1")
    service = Slow()
    service.gate.set()
    client = TestClient(create_app(service, token="secret", host="0.0.0.0"))
    assert [client.get("/route").status_code for _ in range(3)] == [401] * 3
    assert request(client, "http").status_code == 200


def test_a_bad_setting_stops_the_start(monkeypatch):
    monkeypatch.setenv("SPI_MAX_CONCURRENT", "0")
    with pytest.raises(ValueError, match="SPI_MAX_CONCURRENT"):
        create_app(registry.Service, token="")
