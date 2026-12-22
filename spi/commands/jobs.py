"""spi shards / gate / apply: the summary job's shard writer, row gates plus Haiku judge, and tree apply."""
import json
import sys
import time

from jobs import apply as japply
from jobs import gates, judge, runner, shards
from jobs.common import (Scope, append_jsonl, ledger_path, load_claude_env, now_iso, read_jsonl, selection,
                         shards_root)

_budget = runner.ClaudeBudget()


def judge_call(prompt: str):
    """(returncode, stdout, stderr) of one lean call for the judge (the unflagged CLI loads its whole harness)."""
    cmd, stdin = runner.claude_command(judge.JUDGE_MODEL, prompt)
    runner.WORK_DIR.mkdir(parents=True, exist_ok=True)
    rc, out, err, _ = runner._run(cmd, stdin, env=load_claude_env(), timeout=300)
    return rc, out, err


def ask_judge(prompt: str) -> str:
    """One judge call under the daily Claude cap, logged in the ledger; a used-up cap or quota is waited out."""
    while True:
        if not _budget.take():
            print("judge: Claude daily cap reached; waiting for midnight", flush=True)
            time.sleep(runner.seconds_to_midnight())
            continue
        rc, out, err = judge_call(prompt)
        try:
            d = json.loads(out)
        except ValueError:
            d = {}
        bad = rc != 0 or not isinstance(d, dict) or d.get("is_error") or "result" not in d
        quota = bool(bad and runner.QUOTA_RE.search(f"{err}\n{out}"[:4000]))
        append_jsonl(ledger_path(), {"kind": "judge", "engine": "haiku", "model": judge.JUDGE_MODEL,
                                     "status": "quota" if quota else ("engine_error" if bad else "ok"),
                                     "at": now_iso()})
        if quota:
            wait = runner.reset_seconds(f"{err}\n{out}")
            print(f"judge: quota; waiting {wait / 60:.0f} min", flush=True)
            time.sleep(wait)
            continue
        if bad:
            raise RuntimeError(f"claude exit {rc}: {(err or out).strip()[:300]}")
        return d["result"]


def _sel(p):
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--scope", help="one scope slug")
    g.add_argument("--list", help="a works list name (config/works.<name>.txt), core-first")


def _gate(args) -> int:
    slugs = selection(args)
    passed = failed = missing = failed_rows = 0
    flagged, judged, judge_failed = [], 0, 0
    for s in slugs:
        d = shards_root() / s
        ids = gates.shard_ids(d) if d.is_dir() else []
        scope = Scope(s) if ids else None
        for n in ids:
            st, _ = gates.shard_status(d, n, scope)
            passed += st == "passed"
            failed += st == "failed"
            missing += st == "missing"
        if ids:
            failed_rows += sum(1 for n in ids for v in gates.read_state(d, n).values() if v.get("failed"))
            j = judge.judge_scope(s, ask=ask_judge)
            judged += j["judged"]
            judge_failed += j["failed"]
            if j["flagged"]:
                flagged.append(s)
    attempted, sonnet = set(), set()
    wanted = set(slugs)
    for r in read_jsonl(ledger_path()):
        if r.get("kind") == "judge":
            continue
        keys = {k for k in runner.members_of(r) if k[0] in wanted}
        attempted |= keys
        if r.get("engine") == "sonnet":
            sonnet |= keys
    fb_rate = len(sonnet) / len(attempted) if attempted else 0.0
    jf_rate = judge_failed / judged if judged else 0.0
    if args.json:
        print(json.dumps({"passed": passed, "failed": failed, "missing": missing, "judge_fail_rate": jf_rate,
                          "sonnet_fallback_rate": fb_rate, "judged": judged, "judge_flagged_scopes": flagged,
                          "failed_rows": failed_rows}))
    else:
        print(f"shards passed: {passed} failed: {failed}")
        print(f"shards missing: {missing} failed: {failed}")
    if flagged:
        print("judge fail rate over 10%, re-run: " + ", ".join(flagged), file=sys.stderr)
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("shards", help="write summary shard inputs (core-first, bottom-up, resumable)")
    _sel(p)
    p.set_defaults(func=shards.run)
    p = subparsers.add_parser("gate", help="row gates and the Haiku spot-judge over existing shard outputs")
    _sel(p)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--report", action="store_true", help="print the two shard-count lines (default)")
    g.add_argument("--json", action="store_true")
    p.set_defaults(func=_gate)
    p = subparsers.add_parser("apply", help="write accepted summaries into the tree JSON")
    _sel(p)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--since", help="stamp file: only scopes with output newer than it; updated after the pass")
    p.add_argument("--changed", help="file the slugs of changed trees are added to")
    p.set_defaults(func=japply.run)
