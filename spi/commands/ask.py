"""spi ask "<question>": one search over the whole library through the plugin, on the Claude subscription."""
import asyncio
import dataclasses
import json
import sys


def render(result) -> str:
    lines = [result.answer]
    if result.sources:
        lines += ["", "Sources:"]
        seen = dict.fromkeys((s["ref"], s["url"]) for s in result.sources)
        lines += [f"- {ref}  {url}" for ref, url in seen]
    agents = {kind: result.agents.count(kind) for kind in ("librarian", "reader")}
    lines += ["", f"cost: ${result.cost:.3f}  turns: {result.turns}  time: {result.seconds:.0f} s  "
                  f"librarians: {agents['librarian']}  readers: {agents['reader']}  "
                  f"quotes checked: {len(result.sources)}  dropped quotes: {len(result.dropped)}"
                  + (f"  PARTIAL ({result.reason})" if result.partial else "")]
    return "\n".join(lines)


def _ask(args) -> int:
    from runner import sdk
    from runner.rails import limits_from_env
    try:
        if args.check_init:
            info = asyncio.run(sdk.check_init())
            print(f"plugin: sefaria-pageindex skills: {info['skills']} plugin_errors: {info['plugin_errors']}")
            return 0
        if not args.question:
            print('give a question: spi ask "..."', file=sys.stderr)
            return 2
        limits = limits_from_env(max_turns=args.max_turns)
        result = asyncio.run(sdk.run(args.question, limits, args.model, args.trace_dir))
    except (sdk.SetupError, ValueError) as error:
        print(f"spi ask: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(dataclasses.asdict(result), ensure_ascii=False, indent=2))
    else:
        print(render(result))
    print(f"trace: {result.trace_dir}", file=sys.stderr)
    return 1 if result.partial else 0


def register(subparsers) -> None:
    p = subparsers.add_parser("ask", help="search the library with the plugin, through the Claude Agent SDK")
    p.add_argument("question", nargs="?")
    p.add_argument("--model", help="the lead's model")
    p.add_argument("--max-turns", type=int, help="turn limit (default 250); the dollar limit is SPI_MAX_USD")
    p.add_argument("--json", action="store_true")
    p.add_argument("--trace-dir", help="folder for the trace (default: build/runs/<time>)")
    p.add_argument("--check-init", action="store_true", help="only check that the plugin loads")
    p.set_defaults(func=_ask)
