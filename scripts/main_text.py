"""The main text of every work: apply the corrections of config/main-text.json, and check the choice against Sefaria.

  python scripts/main_text.py apply     download the files the corrections name; write them into the work lists and fills
  python scripts/main_text.py check     every pinned work against Sefaria's versions (public API, three requests at a time);
                                        exit 1 when a work has a finding that config/main-text.json does not accept,
                                        or could not be checked. Run it before every library release. It needs the
                                        export files (snapshot and merged cache) and the generated library.
  python scripts/main_text.py check --offline     only the checks that need no network
A work read from Sefaria's merged text has no version of its own to compare; such works are counted, not compared.

Findings of check:
  machine     the main text, or a file that fills it, is a machine translation
  twice       main and second text are the same file or language, or the second is merged and holds the main version,
              so passages would be printed twice
  not primary / lower priority      Sefaria has a primary version with a higher priority, or ours is not primary
  other first      several primary versions share the first place, ours is one, and Sefaria shows another
  not checked      a file or an answer the check needs is missing
  gone        Sefaria has no version of that name (and none that differs only in "Sefaria", case or punctuation)
"""
import argparse
import collections
import hashlib
import http.client
import json
import re
import sys
import time
import urllib.error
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


def get_fill(rel: str) -> tuple:
    """get_file for a file that fills: the generator reads those from the cache only, so that copy is the one used."""
    target = fl.cache_dir() / rel
    if not target.exists():
        get_file(rel)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((DEFAULT_DEST / rel).read_bytes())
    raw = target.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def fill_pins(chosen, rels: list, merged: bool) -> object:
    """The config/fills.json entry of a main text: the named versions, or merged, that add something to it."""
    pins = []
    for rel in rels:
        data, sha = get_fill(rel)
        chosen, stats, _, _ = fl.fill(chosen, data.get("text"), gen.clean_text)
        if stats["added"]:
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
        data2, fills["files"][second] = get_file(second)
        named2 = {} if rule["second"].endswith("/merged.json") else {"versionTitle": data2["versionTitle"]}
        work["english"] = {"path": second, "source": "pinned" if named2 else "merged", **named2,
                           "lang": rule["second_lang"]}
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


def once(work: dict, fills: dict) -> bool:
    """A main text that comes from the English folder is not repeated as its own translation. True when changed."""
    main, second = work["hebrew"], work["english"]
    if not main["path"] or "/English/" not in main["path"]:
        return False
    if main.get("lang"):             # done before, or set by a rule
        if not second["path"]:
            fills["works"].get(work["title"], {}).pop("english", None)
        return False
    main["lang"] = "en"
    if second["path"]:
        work["english"] = {"path": None, "source": "none"}
    fills["works"].get(work["title"], {}).pop("english", None)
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
    single = [w["title"] for w in doc["works"] if once(w, fills)]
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
    """The API's answer, {} when it knows no such text, or None after three failures."""
    for attempt in range(3):
        try:
            req = urllib.request.Request(API + path, headers={"User-Agent": "sefaria-pageindex version check"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            time.sleep(1.5 * (attempt + 1))
        except (OSError, ValueError, http.client.HTTPException):
            time.sleep(1.5 * (attempt + 1))
    return None


def quoted(ref: str) -> str:
    return urllib.parse.quote(ref.replace(" ", "_"), safe="")


def same_name(a: str, b: str) -> bool:
    """Equal titles, apart from case, punctuation, tags and the word Sefaria (a rename Sefaria made in many works)."""
    def norm(s):
        return "".join(c for c in re.sub(r"<[^>]*>", "", s).replace("Sefaria ", "") if c.isalnum()).lower()
    return norm(a) == norm(b)


def merged_versions(rel):
    """[[version title, source], ...] of a merged file; [] for any other file, None when it is not on this machine."""
    if not rel or not rel.endswith("/merged.json"):
        return []
    path = gen.input_file(DEFAULT_DEST, rel)
    return (read(path).get("versions") or []) if path.exists() else None


def offline_findings(work: dict, fills: dict) -> list:
    out = []
    main, second = work["hebrew"], work["english"]
    pins = fills["works"].get(work["title"], {}).get("hebrew")
    names = [main["versionTitle"]] + [p.get("version", "") for p in (fl.pins(pins) if pins else [])]
    for rel in [main["path"]] + [p["path"] for p in (fl.pins(pins) if pins else [])]:
        held = merged_versions(rel)
        if held is None:
            out.append(("not checked", rel))
        names += [" ".join(map(str, v)) for v in held or []]
    hit = next((n for n in names if n and MACHINE.search(n)), None)
    if hit:
        out.append(("machine", hit[:120]))
    if main["path"] and second["path"]:
        langs = [main.get("lang") or ("en" if "/English/" in main["path"] else "he"), second.get("lang", "en")]
        held = merged_versions(second["path"]) if main.get("lang") else []
        if held is None:
            out.append(("not checked", second["path"]))
        elif main["path"] == second["path"] or langs[0] == langs[1] or main["versionTitle"] in [v[0] for v in held]:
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
    first = "; ".join(sorted(v["versionTitle"] for v in top)[:3])
    if not mine:
        return "gone", first, False
    if not any(v.get("isPrimary") for v in mine):
        return "not primary", first, False
    if not any(v in top for v in mine):
        return "lower priority", first, False
    return "", first, len(top) > 1


def first_shown(refs: list) -> list:
    """The version titles Sefaria's API gives first at these passages; None when a passage got no answer."""
    out = []
    for ref in refs:
        got = ask(f"v3/texts/{quoted(ref)}?version=primary")
        if got is None:
            return None
        if got.get("versions"):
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
        return [("not checked", "no answer from Sefaria")]
    ours = work["hebrew"]["versionTitle"]
    kind, detail, tied = judge(ours, versions)
    if kind:
        return [(kind, detail)]
    if tied:
        refs = sample_refs(work["title"])
        shown = first_shown(refs)
        if not shown:
            why = "the library is not on this machine" if not refs else "no answer from Sefaria for its passages"
            return [("not checked", why)]
        if not any(same_name(s, ours) for s in shown):
            return [("other first", collections.Counter(shown).most_common(1)[0][0])]
    return []


def check(offline=False, report=None, workers=3) -> int:
    works, fills = read(sel.CONFIG / "works.resolved.json")["works"], read(fl.FILLS_PATH)
    accepted = read(RULES).get("accepted", {})

    def reason(title, kind, detail):
        """Why the finding is accepted; an exception holds only while Sefaria's first version is the one it names."""
        known = accepted.get(title, {})
        return known["why"] if known and (known["finding"], known["sefaria"]) == (kind, detail) else ""

    def one(work):
        return offline_findings(work, fills) + ([] if offline else online_findings(work))

    with ThreadPoolExecutor(workers) as pool:
        rows = [{"title": w["title"], "ours": w["hebrew"]["versionTitle"], "finding": k, "detail": d,
                 "accepted": reason(w["title"], k, d)}
                for w, found in zip(works, pool.map(one, works)) for k, d in found]
    if report:
        write(report, rows)
    new = [r for r in rows if not r["accepted"]]
    merged = sum(w["hebrew"]["source"] == "merged-fallback" for w in works)
    for r in new:
        print(f"{r['finding']}: {r['title']} | ours: {r['ours'][:70]} | Sefaria: {r['detail'][:120]}")
    print(f"main text: works {len(works)} findings: {len(new)} accepted: "
          f"{sum(bool(r['accepted']) for r in rows)} read from merged, not compared: {merged}")
    return 1 if new else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["apply", "check"])
    ap.add_argument("--offline", action="store_true", help="check: only what needs no network")
    ap.add_argument("--report", help="check: also write every finding, accepted ones included, to this JSON file")
    a = ap.parse_args(argv)
    return apply() if a.step == "apply" else check(a.offline, a.report)


if __name__ == "__main__":
    sys.exit(main())
