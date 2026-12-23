"""The main text of every work: apply the corrections of config/main-text.json, and check the choice against Sefaria.

  python scripts/main_text.py apply     download the files the corrections name; write them into the work lists and fills
  python scripts/main_text.py check     every work against Sefaria's versions (public API, about 4 minutes); exit 1 when
                                        a work has a finding that config/main-text.json does not accept. Run it before
                                        every library release.
  python scripts/main_text.py check --offline     only the checks that need no network

Findings of check:
  machine     the main text, or a file that fills it, is a machine translation
  twice       main and second text are the same file or language, so every passage would be printed twice
  not primary / lower priority      Sefaria has a primary version with a higher priority, or ours is not primary
  other first      several primary versions share the first place, ours is one, and Sefaria shows another
  gone        Sefaria has no version of that name (and none that differs only in "Sefaria", case or punctuation)
"""
import argparse
import collections
import hashlib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from corpus import fill as fl  # noqa: E402
from corpus import gen  # noqa: E402
from corpus import select as sel  # noqa: E402
from corpus.snapshot import DEFAULT_DEST, fetch  # noqa: E402
from spi import paths  # noqa: E402

RULES = REPO / "config" / "main-text.json"
API = "https://www.sefaria.org/api/"
MACHINE = re.compile(r"(?<!['’])\bAI\b|\bGemini\b|GPT|\bClaude\b|\bOpenAI\b|\bDeepL\b|google translate|machine[- ]translat|"
                     r"automated translat", re.I)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, obj, **kw):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=0, **kw) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- apply

def get_file(rel: str) -> tuple:
    """(parsed file, sha256) of an export file, from the snapshot or the cache, downloaded when neither has it."""
    if not gen.input_file(DEFAULT_DEST, rel).exists():
        _, err = fetch(rel, fl.cache_dir(), None)
        if err:
            raise SystemExit(f"{rel}: {err}")
    raw = gen.input_file(DEFAULT_DEST, rel).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def cached(rel: str):
    """Fill files are read from the cache only: copy one there that so far only the snapshot holds."""
    target = fl.cache_dir() / rel
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((DEFAULT_DEST / rel).read_bytes())


def fill_pins(chosen, rels: list, merged: bool) -> object:
    """The config/fills.json entry of a main text: the named versions, or merged, that add something to it."""
    pins = []
    for rel in rels:
        data, sha = get_file(rel)
        chosen, stats, _, _ = fl.fill(chosen, data.get("text"), gen.clean_text)
        if stats["added"]:
            cached(rel)
            pins.append({"path": rel, "sha256": sha, **({} if merged else {"version": data["versionTitle"]})})
    return (pins[0] if merged else pins) if pins else None


def correct(work: dict, rule: dict, fills: dict) -> None:
    """Set one work's main text, second text and fills in place, by its rule."""
    prefix, lang = work["prefix"], rule.get("lang")
    rel = prefix + rule["main"]
    data, sha = get_file(rel)
    work["hebrew"] = {"versionTitle": data["versionTitle"], "path": rel, "source": "pinned", "exists": True,
                      **({"lang": lang} if lang else {})}
    fills["files"][rel] = sha
    if "second" in rule:
        second = prefix + rule["second"]
        fills["files"][second] = get_file(second)[1]
        work["english"] = {"path": second, "source": "merged", "lang": rule["second_lang"]}
    named = rule.get("fills")
    if named is None:
        rels = [f"{prefix}{'English' if lang == 'en' else 'Hebrew'}/merged.json"] if lang in (None, "en") else []
    else:
        rels = [prefix + f for f in named]
    entry = fills["works"].pop(work["title"], {})
    if "second" in rule:
        entry = {}
    entry.pop("hebrew", None)
    pin = fill_pins(data.get("text"), rels, merged=named is None)
    if pin:
        entry["hebrew"] = pin
    if entry:
        fills["works"][work["title"]] = entry


def once(work: dict) -> bool:
    """A main text that comes from the English folder is not repeated as its own translation. True when changed."""
    main, second = work["hebrew"], work["english"]
    if not main["path"] or "/English/" not in main["path"] or main.get("lang"):
        return False                 # not from the English folder, or done before
    main["lang"] = "en"
    if second["path"]:
        work["english"] = {"path": None, "source": "none"}
    return True


def apply() -> int:
    rules = read(RULES)["works"]
    doc, fills = read(sel.CONFIG / "works.resolved.json"), read(fl.FILLS_PATH)
    by = {w["title"]: w for w in doc["works"]}
    unknown = sorted(set(rules) - set(by))
    if unknown:
        raise SystemExit(f"not in the work list: {unknown}")
    for title, rule in rules.items():
        correct(by[title], rule, fills)
    single = [w["title"] for w in doc["works"] if once(w)]
    write(sel.CONFIG / "works.resolved.json", doc)
    write(fl.FILLS_PATH, fills, sort_keys=True)
    for name in ("all", "core", "stress"):
        path = sel.CONFIG / f"works.{name}.txt"
        titles = [ln.partition("\t")[0] for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        path.write_text("".join(sel.line(by[t]) + "\n" for t in titles), encoding="utf-8")
    print(f"corrected works: {len(rules)}; main text no longer repeated: {len(single)}")
    return 0


# ---------------------------------------------------------------- check

def ask(path: str):
    """The API's answer, or None after three failures."""
    for attempt in range(3):
        try:
            req = urllib.request.Request(API + path, headers={"User-Agent": "sefaria-pageindex version check"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except (OSError, ValueError):
            time.sleep(1.5 * (attempt + 1))
    return None


def quoted(ref: str) -> str:
    return urllib.parse.quote(ref.replace(" ", "_"), safe="")


def same_name(a: str, b: str) -> bool:
    """Equal titles, apart from case, punctuation, tags and the word Sefaria (a rename Sefaria made in many works)."""
    def norm(s):
        return "".join(c for c in re.sub(r"<[^>]*>", "", s).replace("Sefaria ", "") if c.isalnum()).lower()
    return norm(a) == norm(b)


def offline_findings(work: dict, fills: dict) -> list:
    out = []
    main, second = work["hebrew"], work["english"]
    pins = fills["works"].get(work["title"], {}).get("hebrew")
    names = [main["versionTitle"]] + [p.get("version", "") for p in (fl.pins(pins) if pins else [])]
    for rel in [main["path"]] + [p["path"] for p in (fl.pins(pins) if pins else [])]:
        if rel and rel.endswith("merged.json") and gen.input_file(DEFAULT_DEST, rel).exists():
            names += [" ".join(map(str, v)) for v in read(gen.input_file(DEFAULT_DEST, rel)).get("versions") or []]
    hit = next((n for n in names if n and MACHINE.search(n)), None)
    if hit:
        out.append(("machine", hit[:120]))
    if main["path"] and second["path"]:
        langs = [main.get("lang") or ("en" if "/English/" in main["path"] else "he"), second.get("lang", "en")]
        if main["path"] == second["path"] or langs[0] == langs[1]:
            out.append(("twice", second["path"]))
    return out


def priority(v: dict) -> float:
    return float(v.get("priority") or 0)


def judge(ours: str, versions: list) -> tuple:
    """(finding or "", detail, whether other primary versions share the first place)."""
    mine = [v for v in versions if v["versionTitle"] == ours] or [v for v in versions
                                                                  if same_name(v["versionTitle"], ours)]
    primary = [v for v in versions if v.get("isPrimary")]
    top = [v for v in primary if priority(v) == max(map(priority, primary))]
    first = "; ".join(v["versionTitle"] for v in top[:3])
    if not mine:
        return "gone", first, False
    if not any(v.get("isPrimary") for v in mine):
        return "not primary", first, False
    if not any(v in top for v in mine):
        return "lower priority", first, False
    return "", first, len(top) > 1


def first_shown(refs: list) -> list:
    """The version titles Sefaria's API gives first at these passages."""
    out = []
    for ref in refs:
        got = ask(f"v3/texts/{quoted(ref)}?version=primary")
        if got and got.get("versions"):
            out.append(got["versions"][0]["versionTitle"])
    return out


def sample_refs(title: str, scopes_dir=None) -> list:
    """Three passages spread over the work's main text (none when the library is not on this machine)."""
    scopes_dir = Path(scopes_dir or paths.DATA_DIR / "scopes")
    rec = gen.read_scopes_json(scopes_dir, gen.work_slug(title))
    refs = []
    for s in (rec or {}).get("scopes", []):
        with open(scopes_dir / s["sidecar"], encoding="utf-8") as f:
            for row in map(json.loads, filter(str.strip, f)):
                if row["leaf"] and row["he_chars"] and row["he_version"] == rec["he_version"]:
                    refs.append(row["ref"])
    return [refs[int(len(refs) * k)] for k in (.15, .5, .85)] if refs else []


def online_findings(work: dict) -> list:
    if work["hebrew"]["source"] != "pinned":
        return []
    versions = ask("texts/versions/" + quoted(work["title"]))
    if not isinstance(versions, list):
        return [("no answer", "")]
    ours = work["hebrew"]["versionTitle"]
    kind, detail, tied = judge(ours, versions)
    if kind:
        return [(kind, detail)]
    if tied:
        shown = first_shown(sample_refs(work["title"]))
        if shown and not any(same_name(s, ours) for s in shown):
            return [("other first", collections.Counter(shown).most_common(1)[0][0])]
    return []


def check(offline=False, report=None, workers=12) -> int:
    works, fills = read(sel.CONFIG / "works.resolved.json")["works"], read(fl.FILLS_PATH)
    accepted = read(RULES).get("accepted", {})

    def one(work):
        return offline_findings(work, fills) + ([] if offline else online_findings(work))

    with ThreadPoolExecutor(workers) as pool:
        rows = [{"title": w["title"], "ours": w["hebrew"]["versionTitle"], "finding": k, "detail": d,
                 "accepted": accepted.get(w["title"], {}).get(k, "")}
                for w, found in zip(works, pool.map(one, works)) for k, d in found]
    if report:
        write(report, rows)
    unanswered = sum(r["finding"] == "no answer" for r in rows)
    new = [r for r in rows if not r["accepted"] and r["finding"] != "no answer"]
    for r in new:
        print(f"{r['finding']}: {r['title']} | ours: {r['ours'][:70]} | Sefaria: {r['detail'][:120]}")
    print(f"main text: works {len(works)} findings: {len(new)} accepted: "
          f"{sum(bool(r['accepted']) for r in rows)} without an answer: {unanswered}")
    return 1 if new or unanswered else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["apply", "check"])
    ap.add_argument("--offline", action="store_true", help="check: only what needs no network")
    ap.add_argument("--report", help="check: also write every finding, accepted ones included, to this JSON file")
    a = ap.parse_args(argv)
    return apply() if a.step == "apply" else check(a.offline, a.report)


if __name__ == "__main__":
    sys.exit(main())
