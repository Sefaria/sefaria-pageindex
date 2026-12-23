# eval/

- `search-questions.jsonl`: seven questions for the whole search, one per line, with required points, fail conditions and
  bars for cost (USD), time (seconds) and dropped quotes. Six carry `"reviewed": false`: a text expert has not checked
  their refs and points yet, so their results are provisional.
- `grade.py`: grades one stored answer, or compares two result files. It calls no model.
- `kw-gold.jsonl`, `route-gold*.jsonl`: gold sets for keyword search and routing.

## Grade an answer

    uv run python eval/grade.py answer.md --question sefer-hakanah --data DATA_DIR \
        --cost 0.53 --seconds 156 --dropped 5 --run 1 --service-commit SHA --plugin-ref REF \
        --model-lead claude-opus-5-5 --model-librarian claude-sonnet-5-5 --model-reader claude-haiku-4-5-20251001 \
        --marks marks.json --json result.json

The answer is markdown, with or without a ```` ```citations ```` block. `--data` holds `scopes/<scope>.md` (default:
the repo's data folder). It prints a table, then the JSON result. Exit code: 0 pass, 1 fail, 2 needs a human.

A passage counts as reached when the answer cites its ref (citations block, Sefaria link, English ref, or Hebrew
`title chapter:passage`) or quotes at least four words that stand in it, exact after the normalisation of
`runner/quotes.py`. A ref to a whole chapter does not reach a passage in it. Any removed-quote placeholder fails.
A bar whose run fact is not given is listed as `not checked` and does not stop a pass, so give all three.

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

**One model set.** Results are compared only within one set of models; the command refuses otherwise, or when a
result records none. The baseline set is fixed: lead `claude-opus-5-5`, librarian `claude-sonnet-5-5`, reader
`claude-haiku-4-5-20251001`. A move of the app to the 5.6 models is a separate change and needs its own baseline.

## Limit

The passages required of `sefer-hakanah` come from one earlier answer (29 passages behind its quotations). They cannot
credit what only another answer finds, and they are not a full list of what is relevant.
