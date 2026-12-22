"""The HTTP service: every tool of the registry offered on HTTP, at GET and POST /<tool name>."""
import hmac
import json
import os

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from search import registry
from search.limit import Busy, Limiter

TOKEN_VAR = "SPI_HTTP_TOKEN"


def authorised(header: str, token: str) -> bool:
    return hmac.compare_digest((header or "").encode(), f"Bearer {token}".encode())


def create_app(service: registry.Service, token: str = None, host: str = "127.0.0.1") -> FastAPI:
    token = token if token is not None else os.environ.get(TOKEN_VAR, "")
    app = FastAPI(title="Sefaria PageIndex search", docs_url=None, redoc_url=None, openapi_url=None)
    offered = {t.name for t in registry.offered("http")}
    limiter = Limiter(host)

    @app.get("/health")
    def health():
        return {"ok": True, "tools": sorted(offered)}

    @app.api_route("/{name}", methods=["GET", "POST"])
    async def tool(name: str, request: Request):
        if token and not authorised(request.headers.get("authorization"), token):
            return JSONResponse({"error": "a bearer token is required"}, status_code=401)
        if name not in offered:
            return JSONResponse({"error": f"no tool {name!r}"}, status_code=404)
        try:
            limiter.count(token)
            async with limiter.slot():
                return await answer(name, request)
        except Busy as e:
            return e.response()

    async def answer(name: str, request: Request):
        try:
            args = {}
            for key, value in request.query_params.multi_items():
                args.setdefault(key, []).append(value)
            if request.method == "POST":
                body = await request.body()
                if body:
                    value = json.loads(body)
                    if not isinstance(value, dict):
                        raise registry.BadRequest("the body must be a JSON object")
                    args.update(value)
            return JSONResponse(await anyio.to_thread.run_sync(service.call, name, args))
        except (registry.BadRequest, json.JSONDecodeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    return app
