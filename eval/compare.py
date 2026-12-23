"""Compare two sets of grading results (eval/grade.py --compare): one row per question and point, one column per
variant, never a total. Refuses results that do not stand on the same ground."""
import json
from collections import Counter
from pathlib import Path

ROLES = ("lead", "librarian", "reader")
PASS, FAIL, HUMAN, UNCHECKED, INCOMPLETE = "pass", "fail", "needs a human", "not checked", "incomplete"


def _models(variants: dict) -> dict:
    """The one model set of every run of both variants, or a ValueError saying why there is none."""
    seen = {}
    for name, results in variants.items():
        for result in results:
            models = (result.get("run") or {}).get("models")
            if not (isinstance(models, dict) and set(models) == set(ROLES)
                    and all(isinstance(m, str) and m for m in models.values())):
                raise ValueError(f"no models recorded in {name} ({result['question']}): grade it with --model-*")
            seen.setdefault(tuple(models[role] for role in ROLES), name)
    if len(seen) != 1:
        sets = "; ".join(f"{name}: {', '.join(ids)}" for ids, name in seen.items())
        raise ValueError(f"different model sets, results are compared only within one ({sets})")
    return dict(zip(ROLES, next(iter(seen))))


def _same_ground(variants: dict) -> None:
    """Refuse other question sets, a run given twice, and results graded against other questions or books."""
    graded = {}
    for name, results in variants.items():
        keys = [(r["question"], r["run"].get("run")) for r in results]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{name} has the same run twice: give every run its own --run")
        for result in results:
            if graded.setdefault(result["question"], result["inputs"]) != result["inputs"]:
                raise ValueError(f"{result['question']} was graded against a different question or book text")
    if len({frozenset(r["question"] for r in results) for results in variants.values()}) != 1:
        raise ValueError("the two files hold different question sets")


def compare(variants: dict) -> str:
    """{variant name: [results]} as one table: a row per question and point, a column per variant. No total."""
    models = _models(variants)
    _same_ground(variants)
    cells, runs = {}, {name: Counter() for name in variants}       # cells: (question, row) -> {variant: statuses}
    for name, results in variants.items():
        for result in results:
            runs[name][result["question"]] += 1
            rows = result["points"] + result["fail_conditions"] + result["bars"]
            for row in rows + [{"id": "verdict", "status": result["verdict"]}]:
                cells.setdefault((result["question"], row["id"]), {}).setdefault(name, Counter())[row["status"]] += 1

    cases = list(dict.fromkeys(question for question, _ in cells))
    per_case = []
    for name in variants:
        counts = [runs[name][case] for case in cases]
        per_case.append(f"{name} {min(counts)}" + (f" to {max(counts)}" if min(counts) != max(counts) else ""))
    lines = [f"cases: {len(cases)}", f"runs per case: {', '.join(per_case)}",
             "models: " + ", ".join(f"{role} {models[role]}" for role in ROLES)]
    for name, results in variants.items():
        builds = dict.fromkeys(f"service {r['run'].get('service_commit') or 'not recorded'}, "
                               f"plugin {r['run'].get('plugin_ref') or 'not recorded'}" for r in results)
        lines.append(f"{name}: {'; '.join(builds)}")
    lines += ["", "| question | point | " + " | ".join(variants) + " |", "|---" * (len(variants) + 2) + "|"]
    order = (PASS, FAIL, HUMAN, INCOMPLETE, UNCHECKED)
    for question, row in sorted(cells, key=lambda key: cases.index(key[0])):
        columns = [", ".join(f"{status} {cells[question, row][name][status]}" for status in order
                             if cells[question, row].get(name, {}).get(status)) or "-" for name in variants]
        lines.append(f"| {question} | {row} | " + " | ".join(columns) + " |")
    return "\n".join(lines)


def load_results(path) -> list:
    """A result file holds one result of --json, or a JSON list of them."""
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    results = loaded if isinstance(loaded, list) else [loaded]
    needed = {"question", "points", "fail_conditions", "bars", "verdict", "run", "inputs"}
    if not results or not all(isinstance(r, dict) and needed <= set(r) and isinstance(r["run"], dict)
                              for r in results):
        raise ValueError(f"{path} does not hold results of this grader")
    return results
