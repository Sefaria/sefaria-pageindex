"""The MCP server over the same registry, on stdio or streamable HTTP."""
import logging

import anyio
import mcp_types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from starlette.responses import JSONResponse
from starlette.routing import Route

from search import registry
from search.app import authorised
from search.limit import Busy, Limiter

log = logging.getLogger(__name__)

INSTRUCTIONS = ("Search the whole Sefaria library without vectors. Write several queries in Hebrew and English for "
                "route, open a few scopes with get_structure, then read passages with get_content. Quote only text "
                "that get_content returned. For a question about one work as a whole, call reading_plan and read "
                "every range it names; other_works then finds the subject in the author's other works, to read "
                "and to keep apart from the answer about the work.")


def build_server(service: registry.Service, transport: str) -> Server:
    tools = {t.name: t for t in registry.offered(transport)}

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=[
            types.Tool(name=t.name, description=t.description, input_schema=t.schema,
                       annotations=types.ToolAnnotations(read_only_hint=True))
            for t in tools.values()])

    async def call_tool(ctx, params):
        def answer(text, error=False):
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)

        if params.name not in tools:
            return answer(f"no tool {params.name!r}", True)
        try:
            result = await anyio.to_thread.run_sync(service.call, params.name, dict(params.arguments or {}))
        except registry.BadRequest as e:
            return answer(str(e), True)
        except Exception as e:                  # the client gets the reason, the log gets the trace
            log.exception("tool %s failed", params.name)
            return answer(f"{params.name} failed: {type(e).__name__}", True)
        return answer(registry.dumps(result))

    return Server("sefaria-pageindex", instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool)


def run_stdio(service: registry.Service) -> None:
    server = build_server(service, "stdio")

    async def main():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)


def http_app(service: registry.Service, host: str = "127.0.0.1", token: str = ""):
    """The streamable HTTP app at /mcp, with /health; a token, when set, is required on everything but /health, and
    so are the limits of search.limit."""
    async def health(request):
        return JSONResponse({"ok": True})

    app = build_server(service, "http").streamable_http_app(
        host=host, custom_starlette_routes=[Route("/health", health)])
    limiter = Limiter(host)

    async def guarded(scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            await app(scope, receive, send)
            return
        if token:
            header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
            if not authorised(header, token):
                await JSONResponse({"error": "a bearer token is required"}, status_code=401)(scope, receive, send)
                return
        try:
            limiter.count(token)
            # calls arrive by POST; a GET is the long-lived notification stream and would keep its slot for ever
            if scope["method"] != "POST":
                await app(scope, receive, send)
                return
            async with limiter.slot():
                await app(scope, receive, send)
        except Busy as e:
            await e.response()(scope, receive, send)

    return guarded
