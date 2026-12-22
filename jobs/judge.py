"""Haiku spot-judge: scores 2% of passed rows (at least 1 per scope) for faithfulness, 0 to 2; cached per shard."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from jobs import gates
from jobs.common import JUDGE_RATE, JUDGE_SCOPE_FAIL, Scope, load_claude_env, shards_root

JUDGE_MODEL = "claude-haiku-5-5"
MAX_TEXT_CHARS = 40_000

PROMPT = (
    "You check a summary of a Jewish text against the text itself. Score faithfulness from 0 to 2:\n"
    "2 = every claim is supported by the text; 1 = minor imprecision or small omission; "
    "0 = states something the text does not say, or is about something else.\n"
    "Answer with only one JSON object and nothing else: {\"score\": 0|1|2}.\n\n"
    "NODE: %s\n\nTEXT:\n%s\n\nSUMMARY:\n%s\n")


def h(ref: str) -> float:
    return int(hashlib.sha1(ref.encode("utf-8")).hexdigest()[:8], 16) / 0x100000000


def sample(refs: list[str], rate: float = JUDGE_RATE) -> list[str]:
    """Deterministic: refs whose hash falls under the rate; at least one (the lowest hash) when refs is not empty."""
    if not refs:
        return []
    picked = [r for r in refs if h(r) < rate]
    return picked or [min(refs, key=h)]


def run_claude(prompt: str, model: str = JUDGE_MODEL, timeout: int = 300) -> str:
    """One claude -p call; the prompt goes on stdin. Raises RuntimeError on failure."""
    p = subprocess.run(["claude", "-p", "--model", model, "--output-format", "json"], input=prompt,
                       capture_output=True, text=True, timeout=timeout, env=load_claude_env(),
                       cwd=os.environ.get("JOBS_WORK_DIR") or None)
    if p.returncode != 0:
        raise RuntimeError(f"claude exit {p.returncode}: {p.stderr.strip()[:300]}")
    try:
        d = json.loads(p.stdout)
    except ValueError as e:
        raise RuntimeError(f"claude output not JSON: {p.stdout[:200]}") from e
    if isinstance(d, dict) and d.get("is_error"):
        raise RuntimeError(f"claude error: {str(d.get('result'))[:300]}")
    return d.get("result", "") if isinstance(d, dict) else str(d)


def parse_score(text: str):
    m = re.search(r'"score"\s*:\s*([012])', text or "")
    return int(m.group(1)) if m else None


def judge_scope(slug: str, shards_dir: Path | None = None, scopes_dir=None, ask=None) -> dict:
    """Judge the sampled passed rows of one scope. Returns {judged, failed, scores, flagged}.
    Results are cached in <n>.judge.json keyed by ref and the summary's hash; cached rows are never re-asked."""
    ask = ask or run_claude
    sdir = (Path(shards_dir) if shards_dir else shards_root()) / slug
    scope = None
    passed_rows = []       # (shard, ref, summary)
    for n in gates.shard_ids(sdir):
        if not (sdir / f"{n}.out.json").exists():
            continue
        scope = scope or Scope(slug, scopes_dir)
        status, res = gates.shard_status(sdir, n, scope)
        if status != "passed":
            continue
        out = gates.read_json(sdir / f"{n}.out.json")
        summ = {r["ref"]: r["summary"] for r in out["rows"]}
        passed_rows += [(n, ref, summ[ref]) for ref, why in res["rows"].items() if not why and ref in summ]
    by_ref = {ref: (n, s) for n, ref, s in passed_rows}
    chosen = sample(sorted(by_ref))
    cache: dict[int, dict] = {}
    scores, errors = {}, 0
    for ref in chosen:
        n, summary = by_ref[ref]
        cp = sdir / f"{n}.judge.json"
        if n not in cache:
            cache[n] = gates.read_json(cp) or {}
        key = hashlib.sha1(summary.encode("utf-8")).hexdigest()[:12]
        hit = cache[n].get(ref)
        if hit and hit.get("sha") == key:
            scores[ref] = hit["score"]
            continue
        text = scope.text(ref)[:MAX_TEXT_CHARS]
        try:
            score = parse_score(ask(PROMPT % (ref, text, summary)))
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            errors += 1
            print(f"judge: {slug} {ref}: {e}", flush=True)
            continue
        if score is None:
            errors += 1
            continue
        cache[n][ref] = {"score": score, "sha": key, "model": JUDGE_MODEL}
        cp.write_text(json.dumps(cache[n], ensure_ascii=False, indent=1), encoding="utf-8")
        scores[ref] = score
    failed = sum(1 for s in scores.values() if s == 0)
    rate = failed / len(scores) if scores else 0.0
    return {"scope": slug, "judged": len(scores), "failed": failed, "errors": errors, "scores": scores,
            "rate": rate, "flagged": bool(scores) and rate > JUDGE_SCOPE_FAIL}
