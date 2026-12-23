"""Grade one search answer against eval/search-questions.jsonl. No model is called.

    uv run python eval/grade.py ANSWER.md --question sefer-hakanah [--data DIR] [--marks MARKS.json]
        [--cost USD] [--seconds N] [--dropped N] [--json OUT]
        [--model-lead ID --model-librarian ID --model-reader ID] [--service-commit SHA] [--plugin-ref REF] [--run N]
    uv run python eval/grade.py --compare A.json B.json

Exit code of a grading: 0 pass, 1 fail, 2 needs a human. Of a comparison: 0, or 3 when it is refused.
See eval/README.md.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from runner.quotes import CUT, inline_quotes, normalise, split_answer  # noqa: E402
from spi.paths import DATA_DIR  # noqa: E402

QUESTIONS = REPO / "eval" / "search-questions.jsonl"
MIN_QUOTE_WORDS = 4                     # a shorter part of a quotation proves no passage
PLACEHOLDER = "[quote removed"
PASS, FAIL, HUMAN, UNCHECKED = "pass", "fail", "needs a human", "not checked"
BARS = ("cost_usd", "seconds", "dropped_quotes")
ROLES = ("lead", "librarian", "reader")
RUN_FACTS = ("models", "service_commit", "plugin_ref", "run")
NUMBER = r"\d+[ab]?(?::\d+)*"
HE_NUMBER = "(?:[א-ת]{1,3}[״\"][א-ת]|[א-ת][׳']?)(?![א-ת])"
GEMATRIA = dict(zip("אבגדהוזחטיכלמנסעפצקרשתךםןףץ",
                    (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400,
                     20, 40, 50, 80, 90)))
SEFARIA_URL = re.compile(r"sefaria\.org(?:\.il)?/([^\s)\]?#]+)")


def load_questions(path) -> dict:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    return {row["id"]: row for row in rows}


def load_passages(question: dict, data_dir) -> dict:
    """{ref: text} of every passage of the question's scopes, from the `### <ref>` headings."""
    passages = {}
    for scope in question["scopes"]:
        ref = None
        for line in (Path(data_dir) / "scopes" / f"{scope['file']}.md").read_text(encoding="utf-8").splitlines():
            heading = re.match(r"#+ (.*?)\s*$", line)
            if heading:
                ref = heading[1]
            elif ref and line.strip():
                passages[ref] = f"{passages.get(ref, '')} {line.strip()}".strip()
    return passages


def cited_refs(answer: str, scopes: list) -> list:
    """Every ref the answer cites: citations block, Sefaria links, English and Hebrew refs in the prose."""
    prose, citations = split_answer(answer)
    refs = [c["ref"] for c in citations]
    for path in SEFARIA_URL.findall(prose):
        match = re.match(r"(.*?)\.(\d+[ab]?(?:\.\d+)*(?:-\d+[ab]?(?:\.\d+)*)?)$", unquote(path).rstrip(".,;:"))
        if match:
            refs.append(f"{match[1].replace('_', ' ')} {match[2].replace('.', ':')}")

    # longest title first, and each match is blanked, so "Sanhedrin" is not read inside "Mishnah Sanhedrin"
    titles = sorted(((alias, s["title"]) for s in scopes for alias in [s["title"], *s.get("aliases", [])]),
                    key=lambda pair: -len(pair[0]))
    rest = SEFARIA_URL.sub(" ", prose)
    for alias, title in titles:
        pattern = re.compile(rf"(?<!\w){re.escape(alias)},? ({NUMBER}(?:\s?[-–]\s?{NUMBER})?)(?!\w)")
        refs += [f"{title} {m[1]}" for m in pattern.finditer(rest)]
        rest = pattern.sub(" ", rest)

    for scope in scopes:
        for he in scope.get("he", []):
            pattern = rf"{re.escape(he)},? (?:פרק )?({HE_NUMBER})(?::({HE_NUMBER}))?"
            for m in re.finditer(pattern, prose):
                numbers = [str(sum(GEMATRIA.get(c, 0) for c in part)) for part in m.groups() if part]
                refs.append(f"{scope['title']} {':'.join(numbers)}")
    return list(dict.fromkeys(refs))


def _parts(number: str) -> tuple:
    return tuple((int(re.match(r"\d+", p)[0]), p.lstrip("0123456789")) for p in number.split(":"))


def covers(cited: str, ref: str) -> bool:
    """The cited ref is `ref`, or lies inside it, or is a range that holds it. A wider ref proves nothing."""
    if cited == ref or cited.startswith(ref + ":"):
        return True
    span = re.match(rf"(.+) ({NUMBER})\s?[-–]\s?({NUMBER})$", cited)
    title, _, number = ref.rpartition(" ")
    if not span or span[1] != title or not re.fullmatch(NUMBER, number):
        return False
    start, end = _parts(span[2]), _parts(span[3])
    if len(end) < len(start):                     # "2:1-3" ends at 2:3
        end = start[:len(start) - len(end)] + end
    wanted = _parts(number)
    return len(start) == len(end) == len(wanted) and start <= wanted <= end


def quoted_parts(answer: str) -> list:
    """The quotations of the answer, cut at "...", each part long enough to identify a passage."""
    prose, citations = split_answer(answer)
    parts = []
    for span in inline_quotes(prose) + [c["quote"] for c in citations]:
        parts += [p for p in (normalise(part) for part in CUT.split(span)) if len(p.split()) >= MIN_QUOTE_WORDS]
    return list(dict.fromkeys(parts))


class Answer:
    def __init__(self, text: str, question: dict, passages: dict):
        self.text = text
        self.prose = split_answer(text)[0]
        self.normal = f" {normalise(text)} "
        self.cited = cited_refs(text, question["scopes"])
        self.quotes = quoted_parts(text)
        self.passages = passages

    def reached(self, ref: str) -> str:
        """How the answer reaches `ref` (cited, or quoted words that stand in it), or ""."""
        inside = [text for key, text in self.passages.items() if key == ref or key.startswith(ref + ":")]
        if not inside:
            raise ValueError(f"not in the data folder: {ref}")
        hay = f" {normalise(' '.join(inside))} "
        for cited in self.cited:
            if covers(cited, ref):
                return f"cited as {cited}"
        for part in self.quotes:
            if f" {part} " in hay:
                return f"quoted: {part}"
        return ""


def code_check(point: dict, answer: Answer) -> tuple:
    """(True / False / None when there is nothing for code to check, the evidence lines)."""
    results, evidence = [], []
    for need in point.get("any_refs", []):
        hits = 0
        for item in need["of"]:
            found = [(ref, how) for ref in ([item] if isinstance(item, str) else item)
                     if (how := answer.reached(ref))]
            hits += bool(found)
            evidence += [f"{ref}: {how}" for ref, how in found[:1]]
        names = ", ".join(i if isinstance(i, str) else " / ".join(i) for i in need["of"])
        results.append(hits >= need["min"])
        if hits < need["min"]:
            evidence.append(f"reached {hits} of the {need['min']} needed from: {names}")
    for alternatives in point.get("words", []):
        hit = next((w for w in alternatives if f" {normalise(w)} " in answer.normal), None)
        results.append(hit is not None)
        evidence.append(f"words present: {hit}" if hit else f"words missing: {' | '.join(alternatives)}")
    return (all(results) if results else None), evidence


def grade(question: dict, text: str, data_dir=DATA_DIR, marks: dict | None = None,
          facts: dict | None = None) -> dict:
    marks, facts = marks or {}, facts or {}
    known = {p["id"] for p in question["points"] + question["fail"]}
    if set(marks) - known or set(marks.values()) - {PASS, FAIL}:
        raise ValueError(f"marks must be pass or fail on the ids of {question['id']}; got {marks}")
    models = facts.get("models")
    if models and (set(models) != set(ROLES) or not all(models.values())):
        raise ValueError(f"models needs full ids for lead, librarian and reader together; got {models}")
    answer = Answer(text, question, load_passages(question, data_dir))

    points = []
    for point in question["points"]:
        ok, evidence = code_check(point, answer)
        if ok is False or marks.get(point["id"]) == FAIL:
            status = FAIL
        elif point["human"] or ok is None:
            status = marks.get(point["id"], HUMAN)
        else:
            status = PASS
        points.append({"id": point["id"], "statement": point["statement"], "status": status,
                       "code": {True: PASS, False: FAIL, None: UNCHECKED}[ok], "evidence": evidence})

    conditions = []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", answer.prose) if s.strip()]
    for condition in question["fail"]:
        seen = [s for s in sentences if any(re.search(h, s, re.I) for h in condition.get("hints", []))]
        conditions.append({"id": condition["id"], "statement": condition["statement"],
                           "status": marks.get(condition["id"], HUMAN), "seen": seen})
    holes = text.count(PLACEHOLDER)
    conditions.append({"id": "no-placeholder", "statement": "no removed-quote placeholder",
                       "status": FAIL if holes else PASS, "seen": [f"{holes} placeholders"] if holes else []})

    bars = []
    for name in BARS:
        limit, value = question.get("bars", {}).get(name), facts.get(name)
        if limit is not None:
            status = UNCHECKED if value is None else PASS if value <= limit else FAIL
            bars.append({"id": name, "limit": limit, "value": value, "status": status})

    statuses = [row["status"] for row in points + conditions + bars]
    verdict = FAIL if FAIL in statuses else HUMAN if HUMAN in statuses else PASS
    return {"question": question["id"], "reviewed": question.get("reviewed"), "verdict": verdict,
            "run": {name: facts.get(name) for name in RUN_FACTS},
            "points": points, "fail_conditions": conditions, "bars": bars}


def table(result: dict) -> str:
    lines = [f"question: {result['question']}"
             + ("  (NOT YET CHECKED BY A TEXT EXPERT)" if result["reviewed"] is False else "")]
    for title, rows in (("points", result["points"]), ("fail conditions", result["fail_conditions"])):
        lines.append(f"-- {title}")
        for row in rows:
            code = f" [code: {row['code']}]" if row["status"] == HUMAN and "code" in row else ""
            lines.append(f"{row['status']:<14} {row['id']:<18} {row['statement']}{code}")
            lines += [f"{'':<34}{line[:110]}" for line in row.get("evidence", []) + row.get("seen", [])]
    lines.append("-- bars")
    lines += [f"{b['status']:<14} {b['id']:<18} {b['value']} (at most {b['limit']})" for b in result["bars"]]
    return "\n".join(lines + [f"VERDICT: {result['verdict']}"])


def _models(variants: dict) -> dict:
    """The one model set of every run of both variants, or a ValueError saying why they cannot be compared."""
    seen = {}
    for name, results in variants.items():
        for result in results:
            models = (result.get("run") or {}).get("models")
            if not models:
                raise ValueError(f"no models recorded in {name} ({result['question']}): grade it with --model-*")
            seen.setdefault(tuple(models[role] for role in ROLES), name)
    if len(seen) != 1:
        sets = "; ".join(f"{name}: {', '.join(ids)}" for ids, name in seen.items())
        raise ValueError(f"different model sets, results are compared only within one ({sets})")
    return dict(zip(ROLES, next(iter(seen))))


def compare(variants: dict) -> str:
    """{variant name: [results]} as one table: a row per question and point, a column per variant. No total."""
    models = _models(variants)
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
    order = (PASS, FAIL, HUMAN, UNCHECKED)
    for question, row in sorted(cells, key=lambda key: cases.index(key[0])):
        columns = [", ".join(f"{status} {cells[question, row][name][status]}" for status in order
                             if cells[question, row].get(name, {}).get(status)) or "-" for name in variants]
        lines.append(f"| {question} | {row} | " + " | ".join(columns) + " |")
    return "\n".join(lines)


def load_results(path) -> list:
    """A result file holds one result of --json, or a JSON list of them."""
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, list) else [loaded]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("answer", nargs="?")
    parser.add_argument("--question")
    parser.add_argument("--compare", nargs=2, metavar=("A.json", "B.json"))
    for role in ROLES:
        parser.add_argument(f"--model-{role}", help="full model id")
    parser.add_argument("--service-commit")
    parser.add_argument("--plugin-ref")
    parser.add_argument("--run", type=int, help="number of this run")
    parser.add_argument("--questions", default=QUESTIONS)
    parser.add_argument("--data", default=DATA_DIR)
    parser.add_argument("--marks", help='{"question": id, "marks": {point id: "pass" | "fail"}}')
    parser.add_argument("--cost", type=float, dest="cost_usd")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--dropped", type=int, dest="dropped_quotes")
    parser.add_argument("--json", help="also write the JSON result here")
    args = parser.parse_args(argv)
    if args.compare:
        first, second = (Path(p).stem for p in args.compare)
        names = (first, second) if first != second else (f"{first} (A)", f"{second} (B)")
        try:
            print(compare({name: load_results(path) for name, path in zip(names, args.compare)}))
        except ValueError as error:
            print(f"refused: {error}", file=sys.stderr)
            return 3
        return 0
    if not args.answer or not args.question:
        parser.error("give an answer file and --question, or --compare A.json B.json")

    question = load_questions(args.questions)[args.question]
    marks = {}
    if args.marks:
        sheet = json.loads(Path(args.marks).read_text(encoding="utf-8"))
        if sheet["question"] != question["id"]:
            raise ValueError(f"these marks are for {sheet['question']}, not {question['id']}")
        marks = sheet["marks"]
    facts = {name: getattr(args, name) for name in BARS + RUN_FACTS[1:]}
    models = {role: getattr(args, f"model_{role}") for role in ROLES}
    facts["models"] = models if any(models.values()) else None
    result = grade(question, Path(args.answer).read_text(encoding="utf-8"), args.data, marks, facts)
    if facts["models"] is None:
        print("models not recorded: this result cannot be compared", file=sys.stderr)
    dumped = json.dumps(result, ensure_ascii=False, indent=1)
    if args.json:
        Path(args.json).write_text(dumped + "\n", encoding="utf-8")
    print(table(result))
    print(dumped)
    return {PASS: 0, FAIL: 1, HUMAN: 2}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
