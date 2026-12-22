"""spi serve: the read-only HTTP search service. spi mcp: the same tools as an MCP server (stdio, or --http).

Both listen on 127.0.0.1 unless told otherwise; any other address needs a token in SPI_HTTP_TOKEN.
"""
import os
import sys

from search.limit import LOCAL


def _report(message: str) -> None:
    print(message, file=sys.stderr, flush=True)          # stdout belongs to the stdio transport


def _service(args):
    from search.registry import Service
    return Service(args.data, args.build_dir, report=_report)


def _token(host: str):
    from search.app import TOKEN_VAR
    token = os.environ.get(TOKEN_VAR, "")
    if host not in LOCAL and not token:
        _report(f"refusing to listen on {host} without a token in {TOKEN_VAR}")
        return None
    return token


def _serve(args) -> int:
    import uvicorn

    from search.app import create_app
    token = _token(args.host)
    if token is None:
        return 2
    uvicorn.run(create_app(_service(args), token, args.host), host=args.host, port=args.port, log_level="warning")
    return 0


def _mcp(args) -> int:
    from search import mcp_server
    if not args.http:
        mcp_server.run_stdio(_service(args))
        return 0
    import uvicorn
    token = _token(args.host)
    if token is None:
        return 2
    uvicorn.run(mcp_server.http_app(_service(args), args.host, token), host=args.host, port=args.port,
                log_level="warning")
    return 0


def register(subparsers) -> None:
    for name, func, text in (("serve", _serve, "read-only HTTP search service"),
                             ("mcp", _mcp, "MCP server over the same tools")):
        p = subparsers.add_parser(name, help=text)
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8726 if name == "serve" else 8727)
        p.add_argument("--data", help="data folder (default: SPI_DATA_DIR or data/)")
        p.add_argument("--build-dir", help="output folder (default: SPI_BUILD_DIR or build/)")
        if name == "mcp":
            p.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
        p.set_defaults(func=func)
