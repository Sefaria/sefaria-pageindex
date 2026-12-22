"""Route a gold file against a running service and report hits by question type and language.

    uv run python scripts/route_gold.py --url http://localhost:8733 eval/route-gold-responsa.jsonl [--json out.json]
"""
import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from accept import Service, check_routing  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("gold")
    ap.add_argument("--url", required=True)
    ap.add_argument("--json", help="write every question's rank and candidates here")
    args = ap.parse_args()
    gold = [json.loads(x) for x in Path(args.gold).read_text(encoding="utf-8").splitlines() if x.strip()]
    svc = Service(args.url)
    res = check_routing(svc, gold, {s for q in gold for s in q["scopes"]})[3]
    for field in (None, "lang", "type"):
        groups = collections.defaultdict(list)
        for r in res:
            groups[r.get(field, "-") if field else "all"].append(r["rank"])
        for name, ranks in groups.items():
            print(f"{name:<8} {len(ranks):>3} questions: in 30: {sum(1 for x in ranks if x)}, "
                  f"in 8: {sum(1 for x in ranks if 0 < x <= 8)}")
    for r in res:
        print(r["id"], r["lang"], r.get("type", "-"), "rank", r["rank"] or "-", "| right", r["scopes"][0], "| top", r["got"][:6])
    if args.json:
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for e in svc.errors[:5]:
        print("error:", e)
    return 1 if svc.errors else 0


if __name__ == "__main__":
    sys.exit(main())
