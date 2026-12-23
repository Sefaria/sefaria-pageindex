"""Grade one search answer against eval/search-questions.jsonl. No model is called.

    uv run python eval/grade.py ANSWER.md --question sefer-hakanah [--data DIR] [--marks MARKS.json]
        [--cost USD] [--seconds N] [--dropped N] [--json OUT]
        [--model-lead ID --model-librarian ID --model-reader ID] [--service-commit SHA] [--plugin-ref REF] [--run N]
    uv run python eval/grade.py --compare A.json B.json

Exit code of a grading: 0 pass, 1 fail, 2 not finished (needs a human, or a bar was not checked). Of a comparison: 0.
3: refused (bad input, or results that may not be compared).
See eval/README.md.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from eval.compare import FAIL, HUMAN, INCOMPLETE, PASS, ROLES, UNCHECKED, compare, load_results  # noqa: E402
from runner.quotes import CUT, found, inline_quotes, normalise, split_answer  # noqa: E402
from spi.paths import DATA_DIR  # noqa: E402

QUESTIONS = REPO / "eval" / "search-questions.jsonl"
MIN_QUOTE_WORDS = 4                     # a shorter part of a quotation proves no passage
# our own literal, not runner.quotes.DROPPED: stored answers hold this text whatever that constant later says
PLACEHOLDER = "[quote removed"
# A range proves a passage only inside one chapter (or page) and only this long. No point here needs more than four
# neighbouring passages; ten leaves room for a quotation that runs on, and a range a reader merely read stays no proof.
MAX_RANGE = 10
BARS = ("cost_usd", "seconds", "dropped_quotes")
RUN_FACTS = ("models", "service_commit", "plugin_ref", "run")
NUMBER = r"\d+[ab]?(?::\d+)*"
HE_NUMBER = "(?:[א-ת]{1,3}[״\"][א-ת]|[א-ת][׳']?)(?![א-ת])"
GEMATRIA = dict(zip("אבגדהוזחטיכלמנסעפצקרשתךםןףץ",
                    (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400,
                     20, 40, 50, 80, 90)))
SEFARIA_URL = re.compile(r"sefaria\.org(?:\.il)?/([^\s)\]?#]+)")
# a title right after "on" or "על" is the base text named by a commentary, not a citation of it
ON = re.compile(r"(?<!\w)on[\s*_\[(\"]+$", re.I)
AL = re.compile(r"(?<![א-ת])ו?על[\s*_\[(\"]+$")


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
    """Every ref the prose cites: Sefaria links, and English and Hebrew refs. The citations block is read apart."""
    prose = split_answer(answer)[0]
    refs = []
    for path in SEFARIA_URL.findall(prose):
        match = re.match(r"(.*?)\.(\d+[ab]?(?:\.\d+)*(?:-\d+[ab]?(?:\.\d+)*)?)$", unquote(path).rstrip(".,;:"))
        if match:
            refs.append(f"{match[1].replace('_', ' ')} {match[2].replace('.', ':')}")

    def longest_first(pairs):
        return sorted(pairs, key=lambda pair: -len(pair[0]))

    def read(pattern, rest, commentary, ref_of) -> str:
        """Collect the matches of one title and blank them, so a shorter title is not read inside a longer one."""
        refs.extend(ref_of(m) for m in pattern.finditer(rest) if not commentary.search(rest[:m.start()]))
        return pattern.sub(lambda m: "·" * len(m[0]), rest)

    rest = SEFARIA_URL.sub(" ", prose)
    english = [(alias, s["title"]) for s in scopes for alias in [s["title"], *s.get("aliases", [])]]
    for alias, title in longest_first(english):
        pattern = re.compile(rf"(?<!\w){re.escape(alias)},? ({NUMBER}(?:\s?[-–]\s?{NUMBER})?)(?!\w)")
        rest = read(pattern, rest, ON, lambda m: f"{title} {m[1]}")

    def hebrew_ref(title, m):
        numbers = [str(sum(GEMATRIA.get(c, 0) for c in part)) for part in m.groups() if part]
        return f"{title} {':'.join(numbers)}"

    for he, title in longest_first([(he, s["title"]) for s in scopes for he in s.get("he", [])]):
        pattern = re.compile(rf"{re.escape(he)},? (?:פרק )?({HE_NUMBER})(?::({HE_NUMBER}))?")
        rest = read(pattern, rest, AL, lambda m: hebrew_ref(title, m))
    return list(dict.fromkeys(refs))


def _parts(number: str) -> tuple:
    return tuple((int(re.match(r"\d+", p)[0]), p.lstrip("0123456789")) for p in number.split(":"))


def _under(key: str, ref: str) -> bool:
    return key == ref or key.startswith(ref + ":")


def _range(cited: str):
    """(parent ref, first number, last number) of a range inside one parent; () if it crosses parents;
    None if `cited` is not a range."""
    span = re.match(rf"(.+) ({NUMBER})\s?[-–]\s?({NUMBER})$", cited)
    if not span:
        return None
    start, end = _parts(span[2]), _parts(span[3])
    if len(end) < len(start):                     # "2:1-3" ends at 2:3
        end = start[:len(start) - len(end)] + end
    if len(start) != len(end) or start[:-1] != end[:-1]:
        return ()
    above = ":".join(f"{number}{letter}" for number, letter in start[:-1])
    return f"{span[1]} {above}" if above else span[1], start[-1], end[-1]


def _siblings(parent: str, passages: dict) -> dict:
    """{(number, letter): ref} of the passages directly under `parent`."""
    pattern = re.compile(rf"{re.escape(parent)}{':' if re.search(r'[0-9][ab]?$', parent) else ' '}(\d+[ab]?)$")
    return {_parts(m[1])[0]: key for key in passages if (m := pattern.match(key))}


def covers(cited: str, ref: str, passages: dict) -> bool:
    """The cited ref is `ref`, or lies inside it, or is a short range that holds it. A wider ref proves nothing."""
    span = _range(cited)
    if span is None:
        return _under(cited, ref)
    if not span:
        return False
    parent, first, last = span
    if _under(parent, ref):
        return True
    wanted_parent, _, number = ref.rpartition(":")
    if wanted_parent != parent or last[0] - first[0] >= MAX_RANGE:
        return False
    chapter = _siblings(parent, passages)
    if chapter and first <= min(chapter) and last >= max(chapter):
        return False                              # a whole chapter written as a range
    return first <= _parts(number)[0] <= last


def passage_of(cited: str, passages: dict) -> str:
    """The text a citation row points at, or "" when the ref is not in the question's scopes."""
    span = _range(cited)
    if span is None:
        keys = [key for key in passages if _under(key, cited)]
    else:
        keys = [key for n, key in _siblings(span[0], passages).items() if span[1] <= n <= span[2]] if span else []
    return " ".join(passages[key] for key in keys)


def quoted_parts(answer: str) -> list:
    """The quotations of the answer, cut at "...", each part long enough to identify a passage."""
    prose, citations = split_answer(answer)
    parts = []
    for span in inline_quotes(prose) + [c["quote"] for c in citations]:
        parts += [p for p in (normalise(part) for part in CUT.split(span)) if len(p.split()) >= MIN_QUOTE_WORDS]
    return list(dict.fromkeys(parts))


class Answer:
    def __init__(self, text: str, question: dict, passages: dict):
        prose, citations = split_answer(text)
        self.prose = prose
        self.normal = f" {normalise(text)} "
        rows = [c["ref"] for c in citations if found(c["quote"], passage_of(c["ref"], passages))]
        self.cited = list(dict.fromkeys(rows + cited_refs(text, question["scopes"])))
        self.quotes = quoted_parts(text)
        self.passages = passages
        self.normals = {key: f" {normalise(value)} " for key, value in passages.items()}

    def reached(self, ref: str, alternatives: list) -> str:
        """How the answer reaches `ref` (cited, or quoted words that stand in it and in no passage outside
        `alternatives`), or ""."""
        inside = [key for key in self.passages if _under(key, ref)]
        if not inside:
            raise ValueError(f"not in the data folder: {ref}")
        for cited in self.cited:
            if covers(cited, ref, self.passages):
                return f"cited as {cited}"
        hay = f" {' '.join(self.normals[key].strip() for key in inside)} "
        elsewhere = [text for key, text in self.normals.items() if not any(_under(key, a) for a in alternatives)]
        for part in self.quotes:
            if f" {part} " in hay and not any(f" {part} " in text for text in elsewhere):
                return f"quoted: {part}"
        return ""

    def has_words(self, phrase: str) -> bool:
        """The phrase stands in the answer. A single Hebrew word may carry attached prefixes."""
        wanted = normalise(phrase)
        prefixes = "[ובהלמשכד]{0,3}" if re.fullmatch("[א-ת]+", wanted) else ""
        return re.search(f" {prefixes}{re.escape(wanted)} ", self.normal) is not None


def _refs(item) -> list:
    return [item] if isinstance(item, str) else item


def code_check(point: dict, answer: Answer) -> tuple:
    """(refs verdict, words verdict, evidence lines); a verdict is None when there is nothing to check."""
    refs, words, evidence = [], [], []
    for need in point.get("any_refs", []):
        hits = 0
        for item in need["of"]:
            # with one hit needed, any listed ref may hold the quoted words; with more, each item stands alone
            allowed = [r for other in (need["of"] if need["min"] == 1 else [item]) for r in _refs(other)]
            got = [(ref, how) for ref in _refs(item) if (how := answer.reached(ref, allowed))]
            hits += bool(got)
            evidence += [f"{ref}: {how}" for ref, how in got[:1]]
        refs.append(hits >= need["min"])
        if hits < need["min"]:
            names = ", ".join(" / ".join(_refs(i)) for i in need["of"])
            evidence.append(f"reached {hits} of the {need['min']} needed from: {names}")
    for alternatives in point.get("words", []):
        hit = next((w for w in alternatives if answer.has_words(w)), None)
        words.append(hit is not None)
        evidence.append(f"words present: {hit}" if hit else f"words missing: {' | '.join(alternatives)}")
    return all(refs) if refs else None, all(words) if words else None, evidence


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def inputs(question: dict, data_dir) -> dict:
    """What a result was graded against: the question row and the book files."""
    return {"question": _hash(json.dumps(question, ensure_ascii=False, sort_keys=True).encode()),
            "scopes": {s["file"]: _hash((Path(data_dir) / "scopes" / f"{s['file']}.md").read_bytes())
                       for s in question["scopes"]}}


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
        refs_ok, words_ok, evidence = code_check(point, answer)
        checked = [v for v in (refs_ok, words_ok) if v is not None]
        ok = all(checked) if checked else None
        # missing words are only evidence where a human judges the meaning; a missing ref always fails
        if refs_ok is False or (words_ok is False and not point["human"]) or marks.get(point["id"]) == FAIL:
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
    verdict = next((v for v in (FAIL, HUMAN) if v in statuses), INCOMPLETE if UNCHECKED in statuses else PASS)
    return {"question": question["id"], "reviewed": question.get("reviewed"), "verdict": verdict,
            "run": {name: facts.get(name) for name in RUN_FACTS}, "inputs": inputs(question, data_dir),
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
    try:
        return run(parser, args)
    except (ValueError, OSError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 3


def run(parser, args) -> int:
    if args.compare:
        first, second = (Path(p).stem for p in args.compare)
        names = (first, second) if first != second else (f"{first} (A)", f"{second} (B)")
        print(compare({name: load_results(path) for name, path in zip(names, args.compare)}))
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
    return {PASS: 0, FAIL: 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
