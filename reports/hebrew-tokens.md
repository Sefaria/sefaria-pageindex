# Hebrew and English tokens per character (tiktoken o200k_base)

hebrew vocalised chars/token: 1.93
hebrew unvocalised chars/token: 2.40
english chars/token: 4.23

## Sample sizes

- hebrew vocalised: 200 segments, 108381 chars, 56051 tokens (Tanakh source texts with nikkud)
- hebrew unvocalised: 200 segments, 196022 chars, 81530 tokens (Bavli, Mishneh Torah, Shulchan Arukh and commentaries, no nikkud)
- english: 200 segments, 152186 chars, 36010 tokens (English merged.json of the same corpora)

## Method

- Source: the pinned snapshot (see data/snapshot-MANIFEST.json); files chosen by the version rule in corpus/select.py.
- Up to 4 non-empty segments of at least 20 chars per randomly ordered file (seed 0), until 200 segments per language.
- HTML tags stripped, entities unescaped, whitespace collapsed; ratio = total characters / total tokens over the sample.
- Vocalised means the segment contains nikkud or cantillation marks (U+0591-U+05C7); unvocalised means none.
