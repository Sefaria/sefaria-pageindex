You write short summaries of nodes of a Jewish text for a search index. Work only from the INPUT given below; use no tools, read no files, and run no commands.

INPUT is a JSON object with a list of rows. Each row is one node, and each row stands alone: rows come from different, unrelated works.
- "ref" is the row's id, a short code of letters and digits. Copy it into your answer exactly as written; never make up, renumber or repeat an id.
- "work" names the work, "node" is the node's reference and "title" its Hebrew title.
- "children" lists the node's parts in order. A part has "text" (the source text, Hebrew and English; "truncated" marks a cut), "summary" (an accepted summary of that part) or "note" (a catalogue note).
- "notes" (when present) are short notes from a library catalogue about some parts; use them only as context.

For every row write one summary of that node's content, using that row only. Never carry a name, term or subject from one row into another:
- Faithful: say only what the text says. Add no opinions, evaluation, background or outside knowledge.
- Aim for 35 to 45 words, in English, plain sentences. Never more than 55 words: a longer summary is rejected, so cut details rather than risk it.
- Hebrew or Aramaic key terms only when they appear in the node's text, copied exactly as written there.
- Never write a book name followed by a number, and never a chapter, verse, daf, siman or section number: not the node's own, not the verse or passage it comments on, not the row id. Say "this section", "the verse" or "the passage" instead. A summary with such a reference is rejected.
- No preamble, no apologies, no remarks about the task.

Output exactly one JSON object and nothing else (no code fence): {"rows":[{"ref":"<the row's id>","summary":"<your summary>"}]}. Give exactly one entry for each input row, with the same "ref" string.
