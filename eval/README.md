# eval/

- `search-questions.jsonl`: seven questions for the whole search, one per line, with required points, fail conditions and
  bars for cost (USD), time (seconds) and dropped quotes. Six carry `"reviewed": false`: a text expert has not checked
  their refs and points yet, so their results are provisional.
- `grade.py`: grades one stored answer, or compares two result files (`compare.py`). It calls no model.
- `kw-gold.jsonl`, `route-gold*.jsonl`: gold sets for keyword search and routing.

## Grade an answer

    uv run python eval/grade.py answer.md --question sefer-hakanah --data DATA_DIR \
        --cost 0.53 --seconds 156 --dropped 5 --run 1 --service-commit SHA --plugin-ref REF \
        --model-lead claude-opus-5-6 --model-librarian claude-haiku-5-5 --model-reader claude-haiku-5-5 \
        --marks marks.json --json result.json

The answer is markdown, with or without a ```` ```citations ```` block. `--data` holds `scopes/<scope>.md` (default:
the repo's data folder). It prints a table, then the JSON result. Verdicts: `pass`, `fail`, `needs a human`, and
`incomplete` when everything else passed but a bar was not checked because its run fact is missing. Exit code: 0 pass,
1 fail, 2 not finished, 3 refused.

A passage counts as reached when the answer does one of these:

- cites its ref in the prose (Sefaria link, English ref, or Hebrew `title chapter:passage`). A title right after "on"
  or "על" is a commentary's and gives no credit. A range counts only inside one chapter or page, up to 10 passages,
  and never when it spans the whole chapter. A ref to a whole chapter does not reach a passage in it.
- cites it in the citations block with a quote that stands in that ref's passage.
- quotes at least four words that stand in it and in no other passage of the question's books (other passages the
  same point accepts do not count against it), exact after the normalisation of `runner/quotes.py`.

Required words are exact too, except that a single Hebrew word may carry attached prefixes. Where a human judges the
point, missing words are shown as evidence and do not fail it. Any removed-quote placeholder fails.

## What a human must still mark

Every row that says `needs a human`: the meaning of a point, and every fail condition. Code never decides these; for
some fail conditions it shows the sentences to look at. A verdict is never `pass` while one is unmarked.

    {"question": "sefer-hakanah", "marks": {"timetable": "pass", "only-hints": "fail"}}

`pass` on a fail condition means the answer is clear of it. A mark cannot turn a failed code check into a pass.

## Compare variants

    uv run python eval/grade.py --compare before.json after.json

A file holds one result, or a JSON list of results for several questions and runs (`jq -s . run*.json > before.json`).
The table has one row per question and point and one column per variant, with the number of cases and of runs per
case above it. There is no total score.

**One model set.** Results are compared only within one set of models. The baseline set is fixed: lead
`claude-opus-5-6`, librarian `claude-haiku-5-5`, reader `claude-haiku-5-5` (since 2026-12-24; before that Sonnet 5.6 led
and was the librarian). The maintainers hold this set's first results. `spi ask` leads with Sonnet unless `--model` says otherwise.
A change of any of them needs a new baseline. Answers made with older sets are not the baseline.

The command also refuses (exit 3) when a result records no models, when the two files hold different questions, when
one file holds the same question and run number twice, or when a question or book file changed between gradings (each
result stores their hashes).

## Limit

The passages required of `sefer-hakanah` come from one earlier answer (29 passages behind its quotations). They cannot
credit what only another answer finds, and they are not a full list of what is relevant.
